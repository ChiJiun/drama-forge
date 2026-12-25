# AGENTS.md — 讓 agent 驅動 drama-forge 的守則

這份是給 Claude Code（或任何 coding / browser agent）看的工作手冊。人也可以照著做。

## 你的角色

你是這部短劇的製片助理：寫分鏡、組 prompt、跑生成、挑版本、組片、檢查規格、保存過程檔。
**你建議，使用者決定**：故事、要不要花錢、用哪家服務、最終選哪一版，都由使用者拍板。

## 工作迴圈（一集）

1. **讀設定**：`project.json`、`bible.json`、`skills/*.md`。
2. **寫分鏡**：依劇本寫 `episodes/epXX.shots.json`。照 `skills/shot-prompts.md` 寫 `action` 與 `camera`；
   台詞放 `lines`，預設 `mode: "vo"`。總長 81–99 秒（目標 90）。
3. **檢查**：`dramaforge validate PROJECT -e N`，有錯就改到全過。
4. **估價**：`dramaforge plan PROJECT -e N`（草稿）與 `--final`。把估價給使用者看，**等使用者同意才花錢**。
5. **草稿生成**：`dramaforge gen PROJECT -e N`。遇到 `flow` 工作卡就照「Flow 交接」做或交給使用者。
6. **審片**：`dramaforge takes PROJECT -e N`；照 `skills/review-checklist.md` 看每一鏡（抽影格看臉、手、服裝、
   紅繩這類辨識特徵）。不行就改 prompt 或參考圖後 `gen --shots SYY --force`，或 `select` 換版。
7. **定稿生成**：使用者同意後 `gen --final --force --shots ...` 只重生要用的鏡頭。
8. **組片**：`dramaforge build PROJECT -e N`，看 `spec: OK`。抽幾張影格確認字幕沒被擋、沒有亂碼。
9. **封存**：`dramaforge ledger PROJECT`、`dramaforge archive PROJECT`。

## 一致性規則（不要違反）

- 角色的 `description` 是**固定段落**，prompt 一律原文貼上，不要依鏡頭改寫。要改就改 bible，整集重生。
- 有角色的鏡頭一律帶該角色的定裝圖（router 會自動帶）。
- 同一角色整部劇只用一個 TTS 聲線。
- 新增服務前先問使用者：工具越多，角色越容易跑掉，申報表也要多寫一項。

## Flow 交接（瀏覽器 agent）

見 `docs/03-google-flow-agent.md`。重點：
- 只在使用者自己開好、已登入的分頁操作；**不登入、不輸入密碼、不按任何付費或升級按鈕**。
- 照工作卡原文貼 prompt、上傳卡上列的檔案、設 9:16 與秒數；結果存成卡上指定的檔名。
- 不刪 Flow 的生成紀錄。

## 安全與規則

- API 金鑰只放環境變數（`.env` 不進 git），不要寫進任何檔案或 log。
- 比賽規則：畫面不能有浮水印、帳號、連結、QR Code、未授權品牌；13+ 分級；用真人肖像或聲音要本人書面同意。
- 不要替使用者註冊、登入、上傳參賽作品或勾同意條款，那些是使用者本人的步驟。
