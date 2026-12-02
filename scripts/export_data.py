"""把 products.xlsx 轉成執行時用的輕量資料：data/products.json + data/images/*.jpg。

Excel 的 95 MB 內嵌圖片在部署環境會拖慢啟動並佔用記憶體，因此圖片會先縮圖成 JPEG，
文字欄位則輸出成 JSON。app.py 只讀這份輸出，不再直接解析 Excel。

用法：
    python scripts/export_data.py
    python scripts/export_data.py --max-side 768 --quality 82
"""

from __future__ import annotations

import argparse
import io
import json
import re
import zipfile
from datetime import date, datetime
from pathlib import Path
from xml.etree import ElementTree as ET

import pandas as pd
from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string
from openpyxl_image_loader import SheetImageLoader
from PIL import Image

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_XLSX = BASE_DIR / "products.xlsx"
DEFAULT_OUTPUT = BASE_DIR / "data"

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_RICHDATA = "http://schemas.microsoft.com/office/spreadsheetml/2017/richdata"
NS_RICHVALUEREL = "http://schemas.microsoft.com/office/spreadsheetml/2022/richvaluerel"
NS_REL_ID = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"

HEADER_ALIASES = {
    "name": {"name", "title", "product", "商品名稱", "名稱", "品名"},
    "description": {"description", "desc", "detail", "商品描述", "描述", "說明", "介紹"},
    "information": {
        "information",
        "info",
        "link",
        "url",
        "more_info",
        "更多資訊",
        "相關連結",
        "連結",
        "網址",
    },
    "expiry_date": {
        "expiry_date",
        "expiry date",
        "expiry",
        "expiration_date",
        "有效日期",
        "到期日",
        "保存期限",
    },
    "image": {"image", "img", "photo", "picture", "圖片", "商品圖片", "照片", "圖"},
}
DEFAULT_COLUMNS = {
    "name": 1,
    "description": 2,
    "information": 3,
    "expiry_date": 4,
    "image": 5,
}


def _floating_images(sheet) -> dict[str, bytes]:
    """以 openpyxl-image-loader 取出浮動圖片，鍵為儲存格座標（如 D2）。"""
    SheetImageLoader._images = {}  # 套件以類別屬性暫存，先清空避免跨表累積
    SheetImageLoader(sheet)
    raw = dict(SheetImageLoader._images)
    SheetImageLoader._images = {}
    return {ref: producer() for ref, producer in raw.items()}


def _incell_images(workbook_path: Path, sheet_name: str) -> dict[str, bytes]:
    """取出 Excel「放置在儲存格內」的圖片（richData 機制，openpyxl 尚未支援）。"""
    with zipfile.ZipFile(workbook_path) as archive:
        names = set(archive.namelist())
        required = {
            "xl/metadata.xml",
            "xl/richData/rdrichvalue.xml",
            "xl/richData/richValueRel.xml",
            "xl/richData/_rels/richValueRel.xml.rels",
        }
        if not required.issubset(names):
            return {}

        metadata = ET.fromstring(archive.read("xl/metadata.xml"))
        value_meta_index: list[int] = []
        for block in metadata.iter(f"{{{NS_MAIN}}}futureMetadata"):
            if block.get("name") != "XLRICHVALUE":
                continue
            for rvb in block.iter(f"{{{NS_RICHDATA}}}rvb"):
                value_meta_index.append(int(rvb.get("i")))

        rich_values = ET.fromstring(archive.read("xl/richData/rdrichvalue.xml"))
        rel_index = [
            int(rv.find(f"{{{NS_RICHDATA}}}v").text)
            for rv in rich_values.iter(f"{{{NS_RICHDATA}}}rv")
        ]

        rich_value_rel = ET.fromstring(archive.read("xl/richData/richValueRel.xml"))
        rel_ids = [
            rel.get(f"{{{NS_REL_ID}}}id")
            for rel in rich_value_rel.iter(f"{{{NS_RICHVALUEREL}}}rel")
        ]

        rels = ET.fromstring(archive.read("xl/richData/_rels/richValueRel.xml.rels"))
        rel_targets = {
            rel.get("Id"): rel.get("Target")
            for rel in rels.iter(f"{{{NS_PKG_REL}}}Relationship")
        }

        sheet_index = 1
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        for position, sheet in enumerate(workbook.iter(f"{{{NS_MAIN}}}sheet"), start=1):
            if sheet.get("name") == sheet_name:
                sheet_index = position
                break

        sheet_path = f"xl/worksheets/sheet{sheet_index}.xml"
        if sheet_path not in names:
            return {}

        media_cache: dict[str, bytes] = {}
        images: dict[str, bytes] = {}
        worksheet = ET.fromstring(archive.read(sheet_path))
        for cell in worksheet.iter(f"{{{NS_MAIN}}}c"):
            vm = cell.get("vm")
            if not vm:
                continue
            rich_value = value_meta_index[int(vm) - 1]
            target = rel_targets.get(rel_ids[rel_index[rich_value]])
            if not target:
                continue
            media_path = "xl/" + target.replace("../", "")
            if media_path not in media_cache:
                media_cache[media_path] = archive.read(media_path)
            images[cell.get("r")] = media_cache[media_path]
    return images


def _resolve_columns(header_row: tuple) -> tuple[dict[str, int], int]:
    """回傳欄位索引（1 起算）與資料起始列。找不到表頭時採用預設欄位配置。"""
    found: dict[str, int] = {}
    for index, value in enumerate(header_row, start=1):
        if not isinstance(value, str):
            continue
        label = value.strip().casefold()
        for field, aliases in HEADER_ALIASES.items():
            if field not in found and label in aliases:
                found[field] = index
    if not found:
        return dict(DEFAULT_COLUMNS), 1
    return {**DEFAULT_COLUMNS, **found}, 2


def _to_date(value) -> pd.Timestamp | None:
    if value is None or value == "" or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, (datetime, date, pd.Timestamp)):
        return pd.Timestamp(value)
    if isinstance(value, (int, float)):
        return pd.Timestamp("1899-12-30") + pd.Timedelta(days=float(value))
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y%m%d", "%d/%m/%Y"):
        try:
            return pd.Timestamp(datetime.strptime(text, fmt))
        except ValueError:
            continue
    parsed = pd.to_datetime(text, errors="coerce")
    return None if pd.isna(parsed) else parsed


def _clean_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and pd.isna(value):
        return ""
    return str(value).strip()


def read_products(xlsx_path: Path) -> list[dict]:
    """讀取 Excel：欄位文字 + 儲存格內嵌圖片（支援浮動圖片與置入儲存格圖片）。"""
    workbook = load_workbook(xlsx_path, data_only=True)
    sheet = workbook.active

    header_row = next(sheet.iter_rows(min_row=1, max_row=1, values_only=True), ())
    columns, first_data_row = _resolve_columns(header_row)

    cell_images: dict[str, bytes] = {}
    for ref, payload in _floating_images(sheet).items():
        cell_images[ref.upper()] = payload
    for ref, payload in _incell_images(xlsx_path, sheet.title).items():
        cell_images.setdefault(ref.upper(), payload)

    images_by_row: dict[int, dict[int, bytes]] = {}
    for ref, payload in cell_images.items():
        match = re.fullmatch(r"([A-Z]+)(\d+)", ref)
        if not match:
            continue
        column = column_index_from_string(match.group(1))
        images_by_row.setdefault(int(match.group(2)), {})[column] = payload

    records = []
    for row_index in range(first_data_row, sheet.max_row + 1):
        name = _clean_text(sheet.cell(row=row_index, column=columns["name"]).value)
        description = _clean_text(
            sheet.cell(row=row_index, column=columns["description"]).value
        )
        information = _clean_text(
            sheet.cell(row=row_index, column=columns["information"]).value
        )
        expiry = _to_date(sheet.cell(row=row_index, column=columns["expiry_date"]).value)
        if not name and not description:
            continue

        row_images = images_by_row.get(row_index, {})
        image_bytes = row_images.get(columns["image"]) or next(
            iter(row_images.values()), None
        )
        records.append(
            {
                "name": name,
                "description": description,
                "information": information,
                "expiry_date": expiry,
                "image": image_bytes,
            }
        )

    workbook.close()
    return records


def _write_image(payload: bytes, target: Path, max_side: int, quality: int) -> None:
    with Image.open(io.BytesIO(payload)) as image:
        image = image.convert("RGB")
        image.thumbnail((max_side, max_side))
        image.save(target, format="JPEG", quality=quality, optimize=True)


def export(xlsx_path: Path, output_dir: Path, max_side: int, quality: int) -> dict:
    records = read_products(xlsx_path)

    images_dir = output_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    for stale in images_dir.glob("*.jpg"):
        stale.unlink()

    products = []
    for index, record in enumerate(records, start=1):
        relative = None
        if record["image"]:
            relative = f"images/{index:03d}.jpg"
            _write_image(record["image"], output_dir / relative, max_side, quality)
        expiry = record["expiry_date"]
        products.append(
            {
                "name": record["name"],
                "description": record["description"],
                "information": record["information"],
                "expiry_date": expiry.strftime("%Y-%m-%d") if expiry is not None else None,
                "image": relative,
            }
        )

    payload = {"source": xlsx_path.name, "products": products}
    (output_dir / "products.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return {
        "products": len(products),
        "with_image": sum(1 for item in products if item["image"]),
        "json_bytes": (output_dir / "products.json").stat().st_size,
        "image_bytes": sum(p.stat().st_size for p in images_dir.glob("*.jpg")),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--xlsx", type=Path, default=DEFAULT_XLSX)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--max-side", type=int, default=768, help="圖片長邊上限（像素）")
    parser.add_argument("--quality", type=int, default=82, help="JPEG 品質")
    args = parser.parse_args()

    if not args.xlsx.exists():
        raise SystemExit(f"找不到 {args.xlsx}")

    summary = export(args.xlsx, args.out, args.max_side, args.quality)
    total_mb = (summary["json_bytes"] + summary["image_bytes"]) / 1e6
    print(
        f"完成：{summary['products']} 筆商品、{summary['with_image']} 張圖片，"
        f"共 {total_mb:.2f} MB → {args.out}"
    )


if __name__ == "__main__":
    main()
