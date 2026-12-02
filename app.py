"""多模態商品檢索：從 products.xlsx 讀取圖文資料，支援關鍵字與以圖搜圖。"""

from __future__ import annotations

import io
import re
import zipfile
from datetime import date, datetime
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np
import pandas as pd
import streamlit as st
from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string
from openpyxl_image_loader import SheetImageLoader
from PIL import Image
from sklearn.metrics.pairwise import cosine_similarity

BASE_DIR = Path(__file__).resolve().parent
EXCEL_PATH = BASE_DIR / "products.xlsx"
MODEL_NAME = "sentence-transformers/clip-ViT-B-32"
THUMB_MAX_SIDE = 640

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


def _thumbnail(image_bytes: bytes) -> bytes:
    with Image.open(io.BytesIO(image_bytes)) as img:
        img = img.convert("RGB")
        img.thumbnail((THUMB_MAX_SIDE, THUMB_MAX_SIDE))
        buffer = io.BytesIO()
        img.save(buffer, format="JPEG", quality=88)
        return buffer.getvalue()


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
    if value is None or value == "" or (isinstance(value, float) and np.isnan(value)):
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
    if isinstance(value, float) and np.isnan(value):
        return ""
    return str(value).strip()


@st.cache_data(show_spinner=False)
def load_products(path_str: str, file_signature: tuple) -> pd.DataFrame:
    """讀取 Excel：欄位文字 + 儲存格內嵌圖片（支援浮動圖片與置入儲存格圖片）。"""
    path = Path(path_str)
    workbook = load_workbook(path, data_only=True)
    sheet = workbook.active

    header_row = next(sheet.iter_rows(min_row=1, max_row=1, values_only=True), ())
    columns, first_data_row = _resolve_columns(header_row)

    cell_images: dict[str, bytes] = {}
    for ref, payload in _floating_images(sheet).items():
        cell_images[ref.upper()] = payload
    for ref, payload in _incell_images(path, sheet.title).items():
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
                "image": _thumbnail(image_bytes) if image_bytes else None,
            }
        )

    workbook.close()
    return pd.DataFrame.from_records(
        records, columns=["name", "description", "information", "expiry_date", "image"]
    )


@st.cache_resource(show_spinner=False)
def load_model():
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(MODEL_NAME)


@st.cache_data(show_spinner=False)
def load_image_embeddings(path_str: str, file_signature: tuple) -> np.ndarray:
    """計算 Excel 內所有商品圖片的 CLIP 特徵向量（已正規化）。"""
    products = load_products(path_str, file_signature)
    model = load_model()
    dimension = (
        model.get_embedding_dimension()
        if hasattr(model, "get_embedding_dimension")
        else model.get_sentence_embedding_dimension()
    )
    embeddings = np.zeros((len(products), dimension), dtype="float32")
    positions = [i for i, payload in enumerate(products["image"]) if payload]
    if positions:
        images = [
            Image.open(io.BytesIO(products["image"][i])).convert("RGB") for i in positions
        ]
        vectors = model.encode(
            images,
            batch_size=8,
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        embeddings[positions] = vectors
    return embeddings


@st.cache_data(show_spinner=False)
def embed_query(image_bytes: bytes) -> np.ndarray:
    model = load_model()
    image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    vector = model.encode(
        [image], convert_to_numpy=True, normalize_embeddings=True, show_progress_bar=False
    )[0]
    return vector.astype("float32")


def filter_by_keyword(products: pd.DataFrame, keyword: str) -> pd.DataFrame:
    needle = keyword.strip().casefold()
    if not needle:
        return products
    mask = products["name"].str.casefold().str.contains(needle, regex=False) | products[
        "description"
    ].str.casefold().str.contains(needle, regex=False)
    return products[mask.fillna(False)]


def sort_by_expiry(products: pd.DataFrame) -> pd.DataFrame:
    return products.sort_values("expiry_date", ascending=True, na_position="last")


def render_description(text: str) -> None:
    blocks: list[str] = []
    bullet_lines: list[str] = []

    def flush_bullets() -> None:
        if bullet_lines:
            blocks.append("\n".join(bullet_lines))
            bullet_lines.clear()

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped[0] in "•·●▪-*":
            bullet_lines.append("- " + stripped.lstrip("•·●▪-* ").strip())
        else:
            flush_bullets()
            blocks.append(stripped)
    flush_bullets()
    st.markdown("\n\n".join(blocks))


def format_expiry(value) -> str:
    if value is None or pd.isna(value):
        return "未提供"
    return pd.Timestamp(value).strftime("%Y-%m-%d")


EXPIRY_BADGES = {
    "expired": '<span class="badge badge-expired">已過期</span>',
    "expiring": '<span class="badge badge-soon">3 個月內到期</span>',
}


def expiry_status(value) -> str | None:
    if value is None or pd.isna(value):
        return None
    expiry = pd.Timestamp(value).normalize()
    today = pd.Timestamp(date.today())
    if expiry < today:
        return "expired"
    if expiry <= today + pd.DateOffset(months=3):
        return "expiring"
    return None


def render_information(value: str) -> None:
    link = value.strip()
    if not link:
        return
    if re.match(r"^https?://", link, flags=re.IGNORECASE):
        st.link_button("🔗 更多資訊", link, width="content")
    else:
        st.caption(f"更多資訊：{link}")


def render_card(row, similarity: float | None) -> None:
    with st.container(border=True):
        image_col, text_col = st.columns([1, 2.4], gap="medium")
        with image_col:
            if row["image"]:
                st.image(row["image"], width="stretch")
            else:
                st.info("沒有圖片")
        with text_col:
            badge = EXPIRY_BADGES.get(expiry_status(row["expiry_date"]), "")
            st.markdown(
                f"#### {row['name'] or '（未命名商品）'}{badge}", unsafe_allow_html=True
            )
            meta = f"**有效日期：** {format_expiry(row['expiry_date'])}"
            if similarity is not None:
                meta += f" ｜ **相似度：** {similarity * 100:.1f}%"
            st.markdown(meta)
            if similarity is not None:
                st.progress(min(max(float(similarity), 0.0), 1.0))
            render_information(row["information"])
            render_description(row["description"])


def main() -> None:
    st.set_page_config(page_title="多模態商品檢索", page_icon="🔍", layout="wide")
    st.markdown(
        """
        <style>
        div[data-testid="stImage"] img {
            border-radius: 12px;
            object-fit: cover;
            width: 100%;
        }
        div[data-testid="stVerticalBlockBorderWrapper"] {
            background: rgba(255, 255, 255, 0.6);
        }
        .badge {
            display: inline-block;
            margin-left: 0.5rem;
            padding: 0.2rem 0.7rem;
            border-radius: 999px;
            font-size: 0.8rem;
            font-weight: 700;
            letter-spacing: 0.02em;
            vertical-align: middle;
            white-space: nowrap;
            box-shadow: 0 1px 2px rgba(16, 24, 40, 0.08);
        }
        .badge-expired {
            background: #fee4e2;
            color: #b42318;
            border: 1px solid #fda29b;
        }
        .badge-soon {
            background: #fef0c7;
            color: #b54708;
            border: 1px solid #fdb022;
        }
        .expiry-legend {
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            gap: 0.6rem;
            margin: 0.4rem 0 1.1rem 0;
            padding: 0.7rem 1rem;
            border-radius: 14px;
            background: #fffcf5;
            border: 1px solid #f2ddb8;
            box-shadow: 0 1px 3px rgba(16, 24, 40, 0.06);
            font-size: 1rem;
        }
        .expiry-legend .legend-title {
            font-weight: 700;
            color: #7a4b12;
            margin-right: 0.2rem;
        }
        .expiry-legend .badge {
            margin-left: 0;
            padding: 0.35rem 1rem;
            font-size: 0.95rem;
            box-shadow: 0 1px 3px rgba(16, 24, 40, 0.12);
        }
        @media (max-width: 640px) {
            .expiry-legend {
                padding: 0.6rem 0.8rem;
                gap: 0.45rem;
                font-size: 0.9rem;
            }
            .expiry-legend .badge {
                padding: 0.3rem 0.75rem;
                font-size: 0.85rem;
            }
        }
        @media (max-width: 640px) {
            div[data-testid="stHorizontalBlock"] {
                flex-wrap: wrap;
            }
            div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
                flex: 1 1 100% !important;
                min-width: 100% !important;
            }
            h1 {
                font-size: 1.6rem !important;
            }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

    st.title("🔍 多模態商品檢索")
    st.caption("用文字關鍵字或上傳商品圖片，快速找出最接近的商品。")
    st.markdown(
        """
        <div class="expiry-legend">
            <span class="legend-title">⚠️ 到期標註</span>
            <span class="badge badge-expired">已過期</span>
            <span class="badge badge-soon">3 個月內到期</span>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if not EXCEL_PATH.exists():
        st.error(f"找不到資料檔：{EXCEL_PATH.name}，請將檔案放在專案根目錄。")
        st.stop()

    signature = (EXCEL_PATH.stat().st_mtime, EXCEL_PATH.stat().st_size)
    with st.spinner("正在讀取商品資料與圖片特徵…"):
        products = load_products(str(EXCEL_PATH), signature)
        embeddings = load_image_embeddings(str(EXCEL_PATH), signature)

    if products.empty:
        st.warning("products.xlsx 中沒有可顯示的商品資料。")
        st.stop()

    search_col, upload_col = st.columns([2, 1.4], gap="medium")
    with search_col:
        keyword = st.text_input(
            "文字關鍵字搜尋",
            placeholder="輸入商品名稱或描述，例如：維他命 C",
            help="不區分大小寫，模糊比對商品名稱與商品描述。",
        )
    with upload_col:
        uploaded = st.file_uploader(
            "上傳圖片搜尋（以圖搜圖）",
            type=["jpg", "jpeg", "png"],
            help="上傳圖片後會以 CLIP 模型比對相似度，移除圖片即恢復全部商品。",
        )

    if uploaded is not None:
        with st.spinner("正在分析上傳的圖片…"):
            query_vector = embed_query(uploaded.getvalue())
        scores = cosine_similarity(embeddings, query_vector.reshape(1, -1)).ravel()
        results = products.assign(similarity=scores)
        results = results.sort_values("similarity", ascending=False)
        if keyword.strip():
            results = filter_by_keyword(results, keyword)
        st.caption(
            f"以圖搜圖結果：共 {len(results)} 筆，依相似度由高到低排列"
            + ("（已套用關鍵字篩選）" if keyword.strip() else "")
        )
        for _, row in results.iterrows():
            render_card(row, float(row["similarity"]))
    else:
        results = sort_by_expiry(filter_by_keyword(products, keyword))
        if keyword.strip():
            st.caption(f"關鍵字「{keyword.strip()}」：共 {len(results)} 筆，依有效日期由近到遠排列")
        else:
            st.caption(f"全部商品：共 {len(results)} 筆，依有效日期由近到遠排列")
        if results.empty:
            st.info("查無符合條件的商品，請換個關鍵字試試。")
        for _, row in results.iterrows():
            render_card(row, None)


if __name__ == "__main__":
    main()
