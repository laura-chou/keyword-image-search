# 多模態商品檢索（Multimodal Excel Search）

商品目錄的 Streamlit 應用程式，提供**文字關鍵字搜尋**與**以圖搜圖**兩種檢索方式。

🔗 **線上 Demo：** <https://multimodal-excel-search-dkrsyapp2xvguzzjfipn4cd.streamlit.app/>

## 功能

- **預設瀏覽**：未輸入條件時顯示全部商品，依有效日期由近到遠排序（越快到期排在越前面）。
- **文字搜尋**：不區分大小寫，模糊比對商品名稱與商品描述。
- **以圖搜圖**：上傳 jpg／png 後，以 CLIP（`clip-ViT-B-32`）計算餘弦相似度，依相似度由高到低排序並顯示百分比；移除上傳的圖片即恢復全部商品。
- **到期提示**：已過期、3 個月內到期的商品會在卡片上顯示徽章，並以不同底色標示。
- **卡片式版面**：圖片與文字並排，手機與桌機皆可瀏覽，每張卡片附「🔗 更多資訊」連結。

## 資料

執行時只讀 `data/`，共 42 筆商品、42 張 768px 圖片，約 4 MB：

```
data/products.json   商品資料
data/images/         商品圖片
```

`data/products.json` 每筆欄位：

| 欄位 | 內容 |
| --- | --- |
| `name` | 商品名稱 |
| `description` | 商品描述 |
| `information` | 商品連結 |
| `expiry_date` | 有效日期，例如 `2027-04-01` |
| `image` | 圖片路徑，相對於 `data/` |

## 專案結構

```
app.py                     Streamlit 主程式，只讀 data/
data/                      商品資料與圖片
scripts/export_data.py     從來源試算表產生 data/
scripts/requirements.txt   轉檔腳本用相依套件
.streamlit/config.toml     固定淺色主題與伺服器設定
requirements.txt           執行 app 用相依套件
```

## 本機執行

```bash
pip install -r requirements.txt
streamlit run app.py
```

首次執行會下載 CLIP 模型（約 600 MB），需要一點時間。

## 更新商品資料

```bash
pip install -r scripts/requirements.txt
python scripts/export_data.py            # 可用 --max-side、--quality 調整圖片
```

腳本會讀取專案根目錄的來源試算表（欄位順序與 `data/products.json` 相同，圖片內嵌於儲存格），
輸出到 `data/`，完成後提交即可。

## 部署

部署於 Streamlit Community Cloud：Repository 選此專案、Branch 選 `main`、Main file path 填 `app.py`。
