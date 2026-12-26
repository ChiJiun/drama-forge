# 03 用 agent 接 Google Flow

Google Flow 目前**沒有公開 API、金鑰或 SDK**，只有網頁（含在 Google AI 訂閱裡）。
所以「agent 接 Flow」有三條路，drama-forge 都留了接口：

| 路線 | 怎麼做 | 費用 | 自動化程度 | 風險 |
|---|---|---|---|---|
| **A. Gemini API**（`gemini-omni`） | 直接呼叫 Flow 背後同一個模型家族 Omni Flash 1.2 | 按秒付費（720p 約 US$0.07/秒） | 全自動 | 中文對白未經官方評估（我們本來就用 TTS 配音） |
| **B. 工作卡 + 瀏覽器 agent**（`flow`） | drama-forge 產出工作卡 → agent 在你**自己已登入的 Chrome** 裡開 Flow、貼 prompt、上傳參考圖、下載結果到 `handoff/inbox/` | 用訂閱額度 | 半自動（agent 操作網頁） | Flow 改版會讓操作步驟失效；請先看 Google 的服務條款是否允許自動化操作 |
| C. 第三方「Flow API」包裝服務 | 用別人的服務驅動你的 Flow 帳號 | 月費 + 訂閱 | 自動 | 非 Google 產品、依賴 Flow 私有後端、要交出帳號權限，不建議 |

**目前採用 B**（使用者決定只用 Google AI Pro 附贈的 Flow 額度，不走付費 API）。A 保留給以後需要全自動時。
兩條路是同一個模型家族，畫面風格可以混用；申報表照實寫「Google Flow／Gemini API，Omni Flash 1.2」。

## 路線 B 的工作卡流程（預設）

1. `gen`／`refs` 產生工作卡（影片卡、定裝圖卡），`flow` 把待做的卡依順序寫成 `handoff/BATCH.md`，並寫出
   `handoff/AGENT_PROMPT.md`（給 Claude in Chrome 等瀏覽器 agent 的操作說明，可以直接貼給它）。
2. 在 Flow 依序生成、直接下載，**不用改檔名**。
3. `flow ingest --from ~/Downloads`：檔名含卡名的直接對上；其餘依下載時間對應 BATCH 順序，並核對片長，
   對不上就停下，不會讓後面整串錯位。只複製，不動你的下載資料夾。
4. 再跑一次 `gen`／`refs` 收件、自動審片、記帳（含 Flow 點數）。
5. 選好版本後 `flow upscale`：為 10 秒內的選定鏡頭產生「升級 1080p」卡（0 點），下載後 `ingest` 會自動換成 1080p 版本。

### 舊版說明

```
dramaforge gen PROJECT -e 1        # router 選到 flow → 寫 handoff/ep01_S03_t01.md + .json，然後停在這一鏡
   ↓ 瀏覽器 agent（或你）照工作卡在 Flow 生成
   ↓ 下載成 handoff/inbox/ep01_S03_t01.mp4
dramaforge gen PROJECT -e 1        # 自動收件 → takes/ep01/S03/t01.mp4、記進 ledger、自動審片
```

一次處理整集：`dramaforge flow PROJECT` 列出每張卡的狀態（待做／已下載待收件／完成），
把所有待做的卡依鏡頭順序寫進 `handoff/BATCH.md`，也會列出 inbox 裡檔名對不上任何卡的影片（多半是檔名打錯）。

工作卡內容：模式（文生／圖生／參考圖／首尾影格）、9:16、秒數、畫質、要附的檔案（已複製到
`handoff/assets/<卡名>/`）、要原文貼上的 prompt、存檔檔名。卡片本身也是過程檔。

給瀏覽器 agent 的守則（寫在 `AGENTS.md`）：
- 只在使用者自己開好、已登入的 Flow 分頁操作；不替使用者登入、不輸入密碼、不改帳號設定。
- 不按任何付費、升級、購買額度的按鈕；額度不足就停下回報。
- 確認可見浮水印設定是關的（個人帳號才有這個設定）。
- 不刪 Flow 專案裡的歷史紀錄，那是「AI 生成」的平台端證據。

## 換帳號與 Gemini App

做好的片段、定裝圖、prompt 都在本機專案裡，不在 Flow，所以換帳號不用從 Flow 搬東西。

- **換 Flow 帳號**：`dramaforge workflow PROJECT --account 帳號B --credits 1000`。沒做完的卡改標新帳號，素材整理到 `handoff/pack/`，在新帳號開專案後先整包上傳。
- **改用 Gemini App**：`dramaforge workflow PROJECT gemini-app`。沒做完的卡會改寫成 Gemini App 的格式。
- **同時登入兩個帳號**：用兩個 Chrome 個人資料，各自登入一個 Google 帳號。登入由使用者做，agent 只用開好的那個視窗。
- 點數跟著帳號走。卡片和 ledger 都會記下是哪個帳號做的；免費升級 1080p 要回到原帳號。
- 不要註冊新帳號來拿免費點數。

Gemini App 的限制（[說明頁](https://support.google.com/gemini/answer/16126339)，2026-12 讀）：最多 5 張參考圖；一般方案每支 3–10 秒，Ultra 到 15 秒；
預設橫式，上傳圖片時跟著圖片比例，所以卡片會要求確認 9:16。說明頁沒寫解析度、每日上限和有沒有可見浮水印，**也還沒實際做過**，第一支要先檢查。

## 路線 A 需要什麼

- 一把 Gemini API 金鑰（Google AI Studio 建立，需開啟付費），放在環境變數 `GEMINI_API_KEY`。
- `pip install "google-genai==2.31.*"`
- 先跑 `dramaforge providers PROJECT` 確認 `gemini-omni ready`，再用一兩個鏡頭試（`gen --shots S01`），
  確認 9:16、參考圖、下載都正常再整集跑。adapter 依官方文件寫成，尚未用真金鑰驗證過。

## 2026-12-25 實測 Flow 介面

- Flow 現在是「專案 + 媒體庫 + 右側 Flow 代理」的介面，代理本身就能從一句話規劃並生成，和 Flova 很像。
- 右上 + 選單有：上傳、新收藏、**建立角色**、**新場景**。角色可用 Nano Banana 2 Lite／2.1／3 生成肖像與全身，
  還能「選取語音」綁定固定聲音，這正好解決角色與聲音一致性；drama-forge 的 `bible.json` 角色直接對應到 Flow 角色。
- 第一次使用會有歡迎頁（兩個選填勾選框：行銷信、使用者研究）與隱私說明（資料保存 18 個月、人工審查），要使用者本人按「繼續」。
- 頁面很重，自動化操作常要等 5–10 秒；連續點擊可能沒反應或重複送出，瀏覽器 agent 每一步都要先截圖確認。

## 2026-12-25 PoC 實際跑完學到的

- **代理面板最可靠**：一次請它生成 3 支 5 秒，它會先報點數（3 支 15 點）再等核准；點數和 drama-forge `plan` 的估算一致。
- **延伸鏡頭會帶黑邊**：在場景編輯器用「延伸」做出的 V2 是 9:16 檔案，但畫面是 720×966 加上下黑邊。
  檔案尺寸檢查抓不到，所以審片加了黑邊偵測（警告），組片時自動切掉黑邊、用模糊背景補滿。延伸也比估算貴（4 秒 12 點）。
  要接續鏡頭時，優先用「上一鏡最後一格當參考圖重生」，延伸只當備案。
- **下載**：每支影片的下載選單有 270p GIF、360p 原始大小、720p 已提升畫質。選 720p 會先提升畫質（約 30–60 秒），
  10 秒內的影片不扣點。Flow 建議一次只提升一支。
- **沒有存到雲端硬碟的選項**：影片只有「下載、分享連結、發布到 YouTube」，專案選單只有重新命名、垃圾桶、刪除。
  分享連結是任何拿到連結的人都能看，且要刪掉原片才能停止分享，不適合拿來傳檔。
- **雲端瀏覽器**：可以登入使用者的 Google 帳號操作 Flow（不用使用者電腦開著），但它下載的檔案不會進到 agent 的工作區，
  所以檔案仍要靠使用者上傳，或使用者電腦的下載資料夾同步到雲端硬碟，再由雲端硬碟 connector 讀取。
- **原生對白**：Omni 1.2 Flash 會依提示詞講台灣華語，三支對白鏡頭都有人聲且嘴有動；字幕時間依人聲能量定位。
  台詞內容是否講對要有人聽過才算數（agent 聽不到聲音）。
