"""Zero-dependency OOXML (.xlsx / .xlsm) reader and writer using Python stdlib."""

from __future__ import annotations

import base64
import ctypes
import hashlib
import io
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Iterable, Optional

_NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

_CELL_REF_RE = re.compile(r"^([A-Z]+)(\d+)$")
_CTRL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _index_to_col_letters(idx: int) -> str:
    n = idx + 1
    out: list[str] = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out.append(chr(ord("A") + rem))
    return "".join(reversed(out))


def _sanitize_xml_text(text: str) -> str:
    return _CTRL_CHAR_RE.sub("", text)


def _extract_cell_text(container: ET.Element) -> str:
    """Extract text from <si> or <is>, ignoring Excel Japanese phonetic <rPh> runs."""
    parts: list[str] = []
    for child in container:
        if child.tag == f"{{{_NS_MAIN}}}t":
            parts.append(child.text or "")
        elif child.tag == f"{{{_NS_MAIN}}}r":
            t_el = child.find(f"{{{_NS_MAIN}}}t")
            if t_el is not None and t_el.text:
                parts.append(t_el.text)
    return "".join(parts).replace("\r\n", "\n")


def _load_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    return [_extract_cell_text(si) for si in root.findall(f"{{{_NS_MAIN}}}si")]


def _resolve_sheet_path(zf: zipfile.ZipFile, sheet_name: Optional[str]) -> str:
    names = set(zf.namelist())
    if "xl/workbook.xml" not in names:
        for candidate in sorted(names):
            if candidate.startswith("xl/worksheets/sheet") and candidate.endswith(".xml"):
                return candidate
        raise ValueError("No worksheet XML found inside workbook.")

    wb = ET.fromstring(zf.read("xl/workbook.xml"))
    rels_map: dict[str, str] = {}
    if "xl/_rels/workbook.xml.rels" in names:
        rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        for rel in rels.findall(f"{{{_NS_PKG_REL}}}Relationship"):
            rid = rel.attrib.get("Id", "")
            target = rel.attrib.get("Target", "")
            if rid and target:
                norm = target.lstrip("/")
                if not norm.startswith("xl/"):
                    norm = f"xl/{norm}"
                rels_map[rid] = norm

    sheets = wb.findall(f".//{{{_NS_MAIN}}}sheet")
    if not sheets:
        raise ValueError("Workbook contains no sheets.")

    chosen = sheets[0]
    if sheet_name is not None:
        matched = [s for s in sheets if s.attrib.get("name") == sheet_name]
        if not matched:
            avail = [s.attrib.get("name", "") for s in sheets]
            raise ValueError(f"Sheet '{sheet_name}' not found. Available: {avail}")
        chosen = matched[0]

    rid = chosen.attrib.get(f"{{{_NS_REL}}}id", "")
    if rid in rels_map and rels_map[rid] in names:
        return rels_map[rid]

    sheet_id = chosen.attrib.get("sheetId", "1")
    fallback = f"xl/worksheets/sheet{sheet_id}.xml"
    if fallback in names:
        return fallback
    return "xl/worksheets/sheet1.xml"


def _aes_cbc_decrypt_win(key: bytes, iv: bytes, ciphertext: bytes) -> Optional[bytes]:
    """Decrypt AES-CBC using Windows CNG (bcrypt.dll) with zero external dependencies."""
    try:
        bcrypt = ctypes.windll.bcrypt  # type: ignore[attr-defined]
    except AttributeError:
        return None
    h_alg = ctypes.c_void_p()
    h_key = ctypes.c_void_p()
    if bcrypt.BCryptOpenAlgorithmProvider(ctypes.byref(h_alg), "AES", None, 0) != 0:
        return None
    try:
        mode = "ChainingModeCBC".encode("utf-16le") + b"\x00\x00"
        if bcrypt.BCryptSetProperty(h_alg, "ChainingMode", mode, len(mode), 0) != 0:
            return None
        if bcrypt.BCryptGenerateSymmetricKey(h_alg, ctypes.byref(h_key), None, 0, key, len(key), 0) != 0:
            return None
        try:
            iv_buf = ctypes.create_string_buffer(iv, len(iv))
            out_buf = ctypes.create_string_buffer(len(ciphertext))
            res_len = ctypes.c_ulong(0)
            st = bcrypt.BCryptDecrypt(
                h_key, ciphertext, len(ciphertext), None, iv_buf, len(iv), out_buf, len(ciphertext), ctypes.byref(res_len), 0
            )
            if st != 0:
                return None
            return out_buf.raw[: res_len.value]
        finally:
            bcrypt.BCryptDestroyKey(h_key)
    finally:
        bcrypt.BCryptCloseAlgorithmProvider(h_alg, 0)


def _read_ole2_streams(raw: bytes) -> dict[str, bytes]:
    """Minimal CFBF (OLE2) stream extractor for MS-OFFCRYPTO EncryptionInfo / EncryptedPackage."""
    if len(raw) < 512:
        return {}
    sec_size = 1 << struct.unpack_from("<H", raw, 30)[0]
    mini_size = 1 << struct.unpack_from("<H", raw, 32)[0]
    dir_first = struct.unpack_from("<i", raw, 48)[0]
    mini_cutoff = struct.unpack_from("<I", raw, 56)[0]
    minifat_first = struct.unpack_from("<i", raw, 60)[0]
    difat_first = struct.unpack_from("<i", raw, 68)[0]
    num_difat = struct.unpack_from("<I", raw, 72)[0]

    fat_sectors = [s for s in struct.unpack_from("<109i", raw, 76) if s >= 0]
    cur_difat = difat_first
    for _ in range(num_difat):
        if cur_difat < 0:
            break
        off = (cur_difat + 1) * sec_size
        if off + sec_size > len(raw):
            break
        entries_per_sec = sec_size // 4
        vals = struct.unpack_from(f"<{entries_per_sec}i", raw, off)
        fat_sectors.extend(s for s in vals[:-1] if s >= 0)
        cur_difat = vals[-1]

    fat: list[int] = []
    entries_per_sec = sec_size // 4
    for s in fat_sectors:
        off = (s + 1) * sec_size
        if off + sec_size <= len(raw):
            fat.extend(struct.unpack_from(f"<{entries_per_sec}i", raw, off))

    def read_chain(start: int) -> bytes:
        out = bytearray()
        cur = start
        seen: set[int] = set()
        while 0 <= cur < len(fat) and cur not in seen:
            seen.add(cur)
            off = (cur + 1) * sec_size
            out.extend(raw[off : off + sec_size])
            cur = fat[cur]
        return bytes(out)

    dir_bytes = read_chain(dir_first)
    entries: dict[str, tuple[int, int]] = {}
    root_start = -1
    for i in range(0, len(dir_bytes), 128):
        e = dir_bytes[i : i + 128]
        if len(e) < 128:
            break
        nlen = struct.unpack_from("<H", e, 64)[0]
        if nlen <= 2 or nlen > 64:
            continue
        name = e[: nlen - 2].decode("utf-16le", errors="ignore")
        etype = e[66]
        start = struct.unpack_from("<i", e, 116)[0]
        size = struct.unpack_from("<Q", e, 120)[0] & 0xFFFFFFFF
        if etype == 5 or name == "Root Entry":
            root_start = start
        elif etype == 2:
            entries[name] = (start, size)

    mini_stream = read_chain(root_start) if root_start >= 0 else b""
    minifat_bytes = read_chain(minifat_first) if minifat_first >= 0 else b""
    minifat = list(struct.unpack(f"<{len(minifat_bytes) // 4}i", minifat_bytes)) if minifat_bytes else []

    streams: dict[str, bytes] = {}
    for name, (start, size) in entries.items():
        if size < mini_cutoff and mini_stream and minifat:
            out = bytearray()
            cur = start
            seen_m: set[int] = set()
            while 0 <= cur < len(minifat) and len(out) < size and cur not in seen_m:
                seen_m.add(cur)
                out.extend(mini_stream[cur * mini_size : (cur + 1) * mini_size])
                cur = minifat[cur]
            streams[name] = bytes(out[:size])
        else:
            streams[name] = read_chain(start)[:size]
    return streams


def _decrypt_agile_velvetsweatshop(ei: bytes, ep: bytes) -> Optional[bytes]:
    """Decrypt MS-OFFCRYPTO Agile package when protected with Excel's default VelvetSweatshop key."""
    if len(ei) < 12 or len(ep) < 16:
        return None
    ver_major, ver_minor = struct.unpack_from("<HH", ei, 0)
    if (ver_major, ver_minor) != (4, 4):
        return None
    try:
        root = ET.fromstring(ei[8:])
    except ET.ParseError:
        return None

    ns = {
        "e": "http://schemas.microsoft.com/office/2006/encryption",
        "p": "http://schemas.microsoft.com/office/2006/keyEncryptor/password",
    }
    kd = root.find("e:keyData", ns)
    ek = root.find(".//p:encryptedKey", ns)
    if kd is None or ek is None:
        return None
    if ek.attrib.get("cipherAlgorithm") != "AES" or ek.attrib.get("cipherChaining") != "ChainingModeCBC":
        return None

    spin = int(ek.attrib["spinCount"])
    salt = base64.b64decode(ek.attrib["saltValue"])
    key_len = int(ek.attrib["keyBits"]) // 8
    h_name = ek.attrib["hashAlgorithm"].lower()

    h = hashlib.new(h_name, salt + "VelvetSweatshop".encode("utf-16le")).digest()
    for i in range(spin):
        h = hashlib.new(h_name, struct.pack("<I", i) + h).digest()

    def make_key(block_key: bytes) -> bytes:
        dk = hashlib.new(h_name, h + block_key).digest()
        if len(dk) < key_len:
            dk = dk + b"\x36" * (key_len - len(dk))
        return dk[:key_len]

    vhi = _aes_cbc_decrypt_win(
        make_key(bytes([0xFE, 0xA7, 0xD2, 0x76, 0x3B, 0x4B, 0x9E, 0x79])),
        salt,
        base64.b64decode(ek.attrib["encryptedVerifierHashInput"]),
    )
    vhv = _aes_cbc_decrypt_win(
        make_key(bytes([0xD7, 0xAA, 0x0F, 0x6D, 0x30, 0x61, 0x34, 0x4E])),
        salt,
        base64.b64decode(ek.attrib["encryptedVerifierHashValue"]),
    )
    if vhi is None or vhv is None:
        return None
    if hashlib.new(h_name, vhi).digest() != vhv[: int(ek.attrib.get("hashSize", "64"))]:
        return None

    skey_full = _aes_cbc_decrypt_win(
        make_key(bytes([0x14, 0x6E, 0x0B, 0xE7, 0xAB, 0xAC, 0xD0, 0xD6])),
        salt,
        base64.b64decode(ek.attrib["encryptedKeyValue"]),
    )
    if skey_full is None:
        return None
    secret_key = skey_full[: int(kd.attrib["keyBits"]) // 8]

    kd_salt = base64.b64decode(kd.attrib["saltValue"])
    kd_block = int(kd.attrib["blockSize"])
    kd_hash = kd.attrib["hashAlgorithm"].lower()
    total_size = struct.unpack_from("<Q", ep, 0)[0]

    pkg_out = bytearray()
    for seg, off in enumerate(range(8, len(ep), 4096)):
        iv = hashlib.new(kd_hash, kd_salt + struct.pack("<I", seg)).digest()[:kd_block]
        dec = _aes_cbc_decrypt_win(secret_key, iv, ep[off : off + 4096])
        if dec is None:
            return None
        pkg_out.extend(dec)

    zip_bytes = bytes(pkg_out[:total_size])
    return zip_bytes if zip_bytes.startswith(b"PK") else None


def _open_ooxml_zip(path: str | Path) -> zipfile.ZipFile:
    """Open .xlsx/.xlsm as a ZipFile, transparently decrypting Excel's VelvetSweatshop wrapper."""
    p = Path(path)
    with p.open("rb") as f:
        head = f.read(8)
    if head.startswith(b"PK"):
        return zipfile.ZipFile(p, "r")

    if head == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raw = p.read_bytes()
        if "EncryptedPackage".encode("utf-16le") in raw or b"EncryptedPackage" in raw:
            streams = _read_ole2_streams(raw)
            ei = streams.get("EncryptionInfo")
            ep = streams.get("EncryptedPackage")
            if ei and ep:
                zip_bytes = _decrypt_agile_velvetsweatshop(ei, ep)
                if zip_bytes is not None:
                    return zipfile.ZipFile(io.BytesIO(zip_bytes), "r")
            raise ValueError(
                "このExcelファイルはパスワード保護（暗号化）されているため直接読み込めません。"
                "Excelでパスワードを解除して保存（またはCSV保存）してから再度読み込んでください。"
            )
        if "Workbook".encode("utf-16le") in raw or "Book".encode("utf-16le") in raw:
            raise ValueError(
                "旧Excel形式（.xls）のため直接読み込めません。"
                ".xlsx（パスワードなし）または CSV 形式で保存し直してから再度読み込んでください。"
            )
        raise ValueError(
            "暗号化またはOLE2形式のExcelファイルのため直接読み込めません。"
            ".xlsx（パスワードなし）またはCSV形式で保存してください。"
        )
    raise ValueError("有効な .xlsx / .xlsm ファイル（ZIP形式）ではありません。")


def list_xlsx_sheets(path: str | Path) -> list[str]:
    """Return worksheet names inside an .xlsx / .xlsm file."""
    with _open_ooxml_zip(path) as zf:
        if "xl/workbook.xml" not in zf.namelist():
            return []
        wb = ET.fromstring(zf.read("xl/workbook.xml"))
    return [
        s.attrib.get("name", "")
        for s in wb.findall(f".//{{{_NS_MAIN}}}sheet")
        if s.attrib.get("name")
    ]


def read_xlsx_rows(path: str | Path, sheet_name: Optional[str] = None) -> list[list[str]]:
    """Read an .xlsx or .xlsm sheet into a 2D list of strings (preserving cell newlines)."""
    with _open_ooxml_zip(path) as zf:
        shared = _load_shared_strings(zf)
        sheet_path = _resolve_sheet_path(zf, sheet_name)
        root = ET.fromstring(zf.read(sheet_path))

    rows_dict: dict[int, dict[int, str]] = {}
    max_col = 0

    for row_el in root.findall(f".//{{{_NS_MAIN}}}sheetData/{{{_NS_MAIN}}}row"):
        r_attr = row_el.attrib.get("r")
        r_idx = (int(r_attr) - 1) if r_attr and r_attr.isdigit() else (max(rows_dict.keys(), default=-1) + 1)
        row_cells = rows_dict.setdefault(r_idx, {})
        next_c = 0
        for c_el in row_el.findall(f"{{{_NS_MAIN}}}c"):
            ref = c_el.attrib.get("r", "")
            m = _CELL_REF_RE.match(ref)
            if m:
                c_idx = _col_letters_to_index(m.group(1))
            else:
                c_idx = next_c
            next_c = c_idx + 1
            if c_idx > max_col:
                max_col = c_idx

            cell_type = c_el.attrib.get("t", "")
            val = ""
            if cell_type == "s":
                v_el = c_el.find(f"{{{_NS_MAIN}}}v")
                if v_el is not None and v_el.text is not None:
                    s_idx = int(v_el.text)
                    val = shared[s_idx] if 0 <= s_idx < len(shared) else ""
            elif cell_type == "inlineStr":
                is_el = c_el.find(f"{{{_NS_MAIN}}}is")
                if is_el is not None:
                    val = _extract_cell_text(is_el)
            else:
                v_el = c_el.find(f"{{{_NS_MAIN}}}v")
                if v_el is not None and v_el.text is not None:
                    val = v_el.text
            row_cells[c_idx] = val.replace("\r\n", "\n")

    if not rows_dict:
        return []

    max_row = max(rows_dict.keys())
    result: list[list[str]] = []
    for r in range(max_row + 1):
        cells = rows_dict.get(r, {})
        row_list = [cells.get(c, "") for c in range(max_col + 1)]
        result.append(row_list)
    return result


def write_xlsx_rows(
    path: str | Path,
    rows: Iterable[Iterable[str]],
    sheet_name: str = "定義情報",
    col_widths: Optional[list[int]] = None,
    header_rows: int = 1,
) -> Path:
    """Write a 2D list of strings to an OOXML .xlsx file with wrapText and frozen headers."""
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    row_list = [[_sanitize_xml_text("" if v is None else str(v)) for v in r] for r in rows]
    num_cols = max((len(r) for r in row_list), default=1)

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        "</Types>"
    )

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )

    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    )

    wb_el = ET.Element("workbook", {"xmlns": _NS_MAIN, "xmlns:r": _NS_REL})
    sheets_el = ET.SubElement(wb_el, "sheets")
    ET.SubElement(sheets_el, "sheet", {"name": sheet_name[:31], "sheetId": "1", "r:id": "rId1"})
    wb_xml = ET.tostring(wb_el, encoding="utf-8", xml_declaration=True)

    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2">'
        '<font><sz val="10"/><name val="Yu Gothic UI"/></font>'
        '<font><b/><sz val="10"/><name val="Yu Gothic UI"/></font>'
        "</fonts>"
        '<fills count="3">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFDCE6F1"/></patternFill></fill>'
        "</fills>"
        '<borders count="2">'
        '<border><left/><right/><top/><bottom/><diagonal/></border>'
        '<border>'
        '<left style="thin"><color rgb="FFB0B0B0"/></left>'
        '<right style="thin"><color rgb="FFB0B0B0"/></right>'
        '<top style="thin"><color rgb="FFB0B0B0"/></top>'
        '<bottom style="thin"><color rgb="FFB0B0B0"/></bottom>'
        "<diagonal/></border>"
        "</borders>"
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="2">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" applyBorder="1" applyAlignment="1">'
        '<alignment vertical="top" wrapText="1"/></xf>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment horizontal="center" vertical="center" wrapText="1"/></xf>'
        "</cellXfs>"
        "</styleSheet>"
    )

    ws_el = ET.Element("worksheet", {"xmlns": _NS_MAIN})
    if header_rows > 0:
        views = ET.SubElement(ws_el, "sheetViews")
        view = ET.SubElement(views, "sheetView", {"workbookViewId": "0"})
        ET.SubElement(
            view,
            "pane",
            {
                "ySplit": str(header_rows),
                "topLeftCell": f"A{header_rows + 1}",
                "activePane": "bottomLeft",
                "state": "frozen",
            },
        )

    if col_widths:
        cols_el = ET.SubElement(ws_el, "cols")
        for idx in range(num_cols):
            w = col_widths[idx] if idx < len(col_widths) else 18
            ET.SubElement(
                cols_el,
                "col",
                {"min": str(idx + 1), "max": str(idx + 1), "width": str(w), "customWidth": "1"},
            )

    sheet_data = ET.SubElement(ws_el, "sheetData")
    for r_idx, row in enumerate(row_list):
        r_num = r_idx + 1
        row_el = ET.SubElement(sheet_data, "row", {"r": str(r_num)})
        style_id = "1" if r_idx < header_rows else "0"
        for c_idx, val in enumerate(row):
            ref = f"{_index_to_col_letters(c_idx)}{r_num}"
            c_el = ET.SubElement(row_el, "c", {"r": ref, "t": "inlineStr", "s": style_id})
            is_el = ET.SubElement(c_el, "is")
            t_el = ET.SubElement(is_el, "t")
            if val.startswith(" ") or val.endswith(" ") or "\n" in val:
                t_el.set(_XML_SPACE, "preserve")
            t_el.text = val

    ws_xml = ET.tostring(ws_el, encoding="utf-8", xml_declaration=True)

    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))
        zf.writestr("_rels/.rels", root_rels.encode("utf-8"))
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels.encode("utf-8"))
        zf.writestr("xl/styles.xml", styles_xml.encode("utf-8"))
        zf.writestr("xl/worksheets/sheet1.xml", ws_xml)

    return dest
