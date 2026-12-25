# 03 用 agent 接 Google Flow

Google Flow 目前**沒有公開 API、金鑰或 SDK**，只有網頁（含在 Google AI 訂閱裡）。
所以「agent 接 Flow」有三條路，drama-forge 都留了接口：

| 路線 | 怎麼做 | 費用 | 自動化程度 | 風險 |
|---|---|---|---|---|
| **A. Gemini API**（`gemini-omni`） | 直接呼叫 Flow 背後同一個模型家族 Omni Flash 1.2 | 按秒付費（720p 約 US$0.07/秒） | 全自動 | 中文對白未經官方評估（我們本來就用 TTS 配音） |
| **B. 工作卡 + 瀏覽器 agent**（`flow`） | drama-forge 產出工作卡 → agent 在你**自己已登入的 Chrome** 裡開 Flow、貼 prompt、上傳參考圖、下載結果到 `handoff/inbox/` | 用訂閱額度 | 半自動（agent 操作網頁） | Flow 改版會讓操作步驟失效；請先看 Google 的服務條款是否允許自動化操作 |
| C. 第三方「Flow API」包裝服務 | 用別人的服務驅動你的 Flow 帳號 | 月費 + 訂閱 | 自動 | 非 Google 產品、依賴 Flow 私有後端、要交出帳號權限，不建議 |

**建議：主線用 A（穩、可重現、每次呼叫都有紀錄），B 當作「訂閱額度還有剩時省錢」的模式。**
兩條路是同一個模型家族，畫面風格可以混用；申報表照實寫「Google Flow／Gemini API，Omni Flash 1.2」。

## 路線 B 的工作卡流程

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

## 路線 A 需要什麼

- 一把 Gemini API 金鑰（Google AI Studio 建立，需開啟付費），放在環境變數 `GEMINI_API_KEY`。
- `pip install google-genai`
- 先跑 `dramaforge providers PROJECT` 確認 `gemini-omni ready`，再用一兩個鏡頭試（`gen --shots S01`），
  確認 9:16、參考圖、下載都正常再整集跑。adapter 依官方文件寫成，尚未用真金鑰驗證過。
