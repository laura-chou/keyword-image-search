# 商品雙模式檢索（Keyword & Image Search）

商品目錄的 Streamlit 應用程式，提供**文字關鍵字搜尋**與**以圖搜圖**兩種各自獨立的檢索方式。

### 功能

- **預設瀏覽**：未輸入條件時顯示全部商品，依有效日期由近到遠排序（越快到期排在越前面）。
- **文字搜尋**：不區分大小寫，模糊比對商品名稱與商品描述。
- **以圖搜圖**：上傳 jpg／png 後，以 CLIP（`clip-ViT-B-32`）計算餘弦相似度，依相似度由高到低排序並顯示百分比；移除上傳的圖片即恢復全部商品。
- **到期提示**：依剩餘天數自動分級——**已過期**（紅）、**1 個月內到期**（橘紅）、**2 個月內到期**（橘）、**3 個月內到期**（黃）——卡片會顯示對應徽章與底色，每次開啟都會以當天日期重新計算，商品會隨時間自動往上一個級別移動。
- **卡片式版面**：圖片與文字並排，手機與桌機皆可瀏覽，每張卡片附「🔗 更多資訊」連結。

### 資料

`data/products.json` 每筆欄位：

| 欄位 | 內容 |
| --- | --- |
| `name` | 商品名稱 |
| `description` | 商品描述 |
| `information` | 商品相關連結 |
| `expiry_date` | 有效日期 |
| `image` | 圖片路徑 |

### 專案結構

```
app.py                     Streamlit 主程式，只讀 data/
data/                      商品資料與圖片
.streamlit/config.toml     固定淺色主題與伺服器設定
.devcontainer/             Dev Container 設定
requirements.txt           相依套件
```

### 本機執行

```bash
pip install -r requirements.txt
streamlit run app.py
```
### Demo

<https://keyword-image-search-pj8xktugshwxv4tsirix8w.streamlit.app/>
