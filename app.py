"""商品雙模式檢索：讀取 data/ 內的輕量商品資料，支援關鍵字與以圖搜圖。"""

from __future__ import annotations

import io
import json
import re
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import streamlit as st
from PIL import Image
from sklearn.metrics.pairwise import cosine_similarity

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
PRODUCTS_PATH = DATA_DIR / "products.json"
IMAGES_DIR = DATA_DIR / "images"
MODEL_NAME = "sentence-transformers/clip-ViT-B-32"

PRODUCT_COLUMNS = ["name", "description", "information", "expiry_date", "image"]


def data_signature() -> tuple:
    """資料檔變動時讓快取失效。"""
    if not PRODUCTS_PATH.exists():
        return ()
    stat = PRODUCTS_PATH.stat()
    images_mtime = IMAGES_DIR.stat().st_mtime_ns if IMAGES_DIR.is_dir() else 0
    return (stat.st_mtime_ns, stat.st_size, images_mtime)


@st.cache_data(show_spinner=False)
def load_products(path_str: str, file_signature: tuple) -> pd.DataFrame:
    """讀取 data/products.json 與對應的圖片。"""
    path = Path(path_str)
    payload = json.loads(path.read_text(encoding="utf-8"))
    records = []
    for item in payload.get("products", []):
        image = None
        relative = item.get("image")
        if relative:
            image_path = path.parent / relative
            if image_path.exists():
                image = image_path.read_bytes()
        expiry = item.get("expiry_date")
        records.append(
            {
                "name": item.get("name") or "",
                "description": item.get("description") or "",
                "information": item.get("information") or "",
                "expiry_date": pd.Timestamp(expiry) if expiry else pd.NaT,
                "image": image,
            }
        )
    return pd.DataFrame.from_records(records, columns=PRODUCT_COLUMNS)


@st.cache_resource(show_spinner=False)
def load_model():
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(MODEL_NAME)


@st.cache_data(show_spinner=False)
def load_image_embeddings(path_str: str, file_signature: tuple) -> np.ndarray:
    """計算所有商品圖片的 CLIP 特徵向量（已正規化）。"""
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
    "1month": '<span class="badge badge-1month">1 個月內到期</span>',
    "2month": '<span class="badge badge-2month">2 個月內到期</span>',
    "3month": '<span class="badge badge-3month">3 個月內到期</span>',
}


def expiry_status(value) -> str | None:
    if value is None or pd.isna(value):
        return None
    remaining_days = (pd.Timestamp(value).normalize() - pd.Timestamp(date.today())).days
    if remaining_days < 0:
        return "expired"
    if remaining_days <= 30:
        return "1month"
    if remaining_days <= 60:
        return "2month"
    if remaining_days <= 90:
        return "3month"
    return None


def render_information(value: str) -> None:
    link = value.strip()
    if not link:
        return
    if re.match(r"^https?://", link, flags=re.IGNORECASE):
        st.link_button("🔗 更多資訊", link, width="content")
    else:
        st.caption(f"更多資訊：{link}")


def render_card(row, similarity: float | None, index: int) -> None:
    status = expiry_status(row["expiry_date"])
    with st.container(border=True, key=f"card-{status or 'normal'}-{index}"):
        image_col, text_col = st.columns([1, 2.4], gap="medium")
        with image_col:
            if row["image"]:
                st.image(row["image"], width="stretch")
            else:
                st.info("沒有圖片")
        with text_col:
            badge = EXPIRY_BADGES.get(status, "")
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


def clear_keyword() -> None:
    st.session_state["keyword"] = ""


def main() -> None:
    st.set_page_config(page_title="商品雙模式檢索", page_icon="🔍", layout="wide")
    st.markdown(
        """
        <style>
        div[data-testid="stImage"] img {
            border-radius: 12px;
            object-fit: cover;
            width: 100%;
        }
        div[class*="st-key-card-"] {
            border-radius: 16px;
            border-color: rgba(128, 128, 128, 0.28);
            box-shadow: 0 1px 3px rgba(16, 24, 40, 0.08);
        }
        div[class*="st-key-card-1month"] {
            background: rgba(224, 79, 22, 0.1);
            border-color: rgba(224, 79, 22, 0.55);
            border-left: 4px solid #e04f16;
        }
        div[class*="st-key-card-2month"] {
            background: rgba(247, 144, 9, 0.1);
            border-color: rgba(247, 144, 9, 0.55);
            border-left: 4px solid #f79009;
        }
        div[class*="st-key-card-3month"] {
            background: rgba(253, 176, 34, 0.08);
            border-color: rgba(253, 176, 34, 0.45);
            border-left: 4px solid #fdb022;
        }
        div[class*="st-key-card-expired"] {
            background: rgba(217, 45, 32, 0.16);
            border-color: rgba(180, 35, 24, 0.7);
            border-left: 4px solid #b42318;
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
        .badge-1month {
            background: #fee6e0;
            color: #b93815;
            border: 1px solid #f9b3a3;
        }
        .badge-2month {
            background: #fef0c7;
            color: #b54708;
            border: 1px solid #fdb022;
        }
        .badge-3month {
            background: #fefbe8;
            color: #a15c07;
            border: 1px solid #f5d98a;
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

    st.title("🔍 商品雙模式檢索")
    st.caption("用文字關鍵字或上傳商品圖片，快速找出最接近的商品。")
    if not PRODUCTS_PATH.exists():
        st.error("找不到資料檔 data/products.json。")
        st.stop()

    signature = data_signature()
    with st.spinner("正在讀取商品資料與圖片特徵…"):
        products = load_products(str(PRODUCTS_PATH), signature)
        embeddings = load_image_embeddings(str(PRODUCTS_PATH), signature)

    if products.empty:
        st.warning("資料檔中沒有可顯示的商品資料。")
        st.stop()

    search_col, upload_col = st.columns([2, 1.4], gap="medium")
    with search_col:
        input_col, clear_col = st.columns([5, 1], gap="small", vertical_alignment="bottom")
        with input_col:
            keyword = st.text_input(
                "文字關鍵字搜尋",
                key="keyword",
                placeholder="輸入商品名稱或描述，例如：維他命 C",
                help="不區分大小寫，模糊比對商品名稱與商品描述。",
            )
        with clear_col:
            st.button(
                "清除",
                key="clear_keyword",
                on_click=clear_keyword,
                disabled=not keyword,
                use_container_width=True,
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
        for index, (_, row) in enumerate(results.iterrows()):
            render_card(row, float(row["similarity"]), index)
    else:
        results = sort_by_expiry(filter_by_keyword(products, keyword))
        if keyword.strip():
            st.caption(f"關鍵字「{keyword.strip()}」：共 {len(results)} 筆，依有效日期由近到遠排列")
        else:
            st.caption(f"全部商品：共 {len(results)} 筆，依有效日期由近到遠排列")
        if results.empty:
            st.info("查無符合條件的商品，請換個關鍵字試試。")
        for index, (_, row) in enumerate(results.iterrows()):
            render_card(row, None, index)


if __name__ == "__main__":
    main()
