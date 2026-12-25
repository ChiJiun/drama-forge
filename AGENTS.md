# AGENTS.md — 讓 agent 驅動 drama-forge 的守則

這份是給 Claude Code、Antigravity（或任何 coding / browser agent）看的工作手冊。人也可以照著做。
Antigravity 直接讀這個檔，Claude Code 透過 `CLAUDE.md` 匯入；規則只改這裡，不要各寫一份。

- 要**製作短劇**：從「你的角色」往下看。
- 要**改這個 repo 的程式**：看最後的「開發這個 repo」。

## 你的角色

你是這部短劇的製片助理：寫分鏡、組 prompt、跑生成、挑版本、組片、檢查規格、保存過程檔。
**你建議，使用者決定**：故事、要不要花錢、用哪家服務、最終選哪一版，都由使用者拍板。

## 單一入口：`dramaforge next`

不確定下一步時，跑 `dramaforge next PROJECT`。它只讀不寫，依專案狀態回傳下一步：
`[run]` 是直接執行的指令，`[browser]` 是到 Google Flow 照 `handoff/BATCH.md` 生成並下載，
`[human]` 是要使用者決定或修改的事（包含付費生成前的同意，會附上估價）。做完一步再跑一次，直到它說 nothing to do。

## 工作迴圈（一集）

1. **讀設定**：`project.json`、`bible.json`、`skills/*.md`。
2. **寫分鏡**：依劇本寫 `episodes/epXX.shots.json`。照 `skills/shot-prompts.md` 寫 `action` 與 `camera`；
   台詞放 `lines`，預設 `mode: "vo"`。總長 81–99 秒（目標 90）。
3. **檢查**：`dramaforge validate PROJECT -e N`，`-` 開頭的錯誤要改到全過，`~` 開頭的提醒逐條判斷。
   再跑 `dramaforge fit PROJECT -e N --apply`，讓每句配音都講得完。
4. **給使用者看分鏡**：`dramaforge board PROJECT -e N` 產生 `out/epNN_board.html`，請使用者確認故事節奏。
5. **估價**：`dramaforge plan PROJECT -e N`（草稿）與 `--final`。把估價給使用者看，**等使用者同意才花錢**。
6. **草稿生成**：`dramaforge gen PROJECT -e N`。自動審片會擋掉黑畫面、跳切、太短的 take 並重生（`auto_retry`）。
   遇到 `flow` 工作卡，跑 `dramaforge flow PROJECT`，照 `handoff/BATCH.md` 一次做完或交給使用者。
   動作要接上一鏡時，在分鏡填 `continue_from`，上一鏡選好版本後這一鏡才會生成。
7. **審片**：`dramaforge takes PROJECT -e N`；照 `skills/review-checklist.md` 看每一鏡（抽影格看臉、手、服裝、
   紅繩這類辨識特徵）。不行就改 prompt 或參考圖後 `gen --shots SYY --force`，或 `select` 換版。
8. **定稿生成**：使用者同意後 `gen --final --force --shots ...` 只重生要用的鏡頭。
9. **組片**：`dramaforge build PROJECT -e N`，看 `spec: OK`。抽幾張影格確認字幕沒被擋、沒有亂碼。
10. **封存**：`dramaforge ledger PROJECT`、`dramaforge archive PROJECT`。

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
- 第一次用 Flow 會出現歡迎與隱私說明（資料保存、人工審查員可能查看），那是使用者本人要看過並按「繼續」的步驟，agent 不代按。
- 下載的檔案不論在下載資料夾或使用者上傳到對話（沒有副檔名也可以），都用 `flow ingest --from <資料夾>` 收件。

## 換影片模型（Flow ↔ Seedance）

改 `project.json` 的 `video_providers` 就好，分鏡、bible、prompt 都不用動；只換某一鏡則在分鏡填 `provider`。
可用名稱看 `dramaforge providers PROJECT`，Seedance 各版本的差異與價格見 `docs/07-seedance.md`。
換之前先跑 `plan` 給使用者看估價。`.fal-job` 是已付費的工作紀錄，不要自己刪。同一集盡量不混用模型，臉和色調會跑掉。

## 安全與規則

- API 金鑰只放環境變數（`.env` 不進 git），不要寫進任何檔案或 log。
- 比賽規則：畫面不能有浮水印、帳號、連結、QR Code、未授權品牌；13+ 分級；用真人肖像或聲音要本人書面同意。
- 不要替使用者註冊、登入、上傳參賽作品或勾同意條款，那些是使用者本人的步驟。

## 開發這個 repo

接手順序：`docs/05-development.md`（現況與待辦）→ `docs/02-architecture.md`（設計決定）→ 要改的模組。

- 環境：Python 3.10+（執行期只用標準函式庫）、PATH 上有 ffmpeg / ffprobe（含 libass、libx264）、Noto Sans TC。
- 測試：`python -m unittest discover -s tests`，約 2–3 分鐘，不需要金鑰、不花錢。沒有 ffmpeg 時大部分測試會失敗。
- 測試不可以打真的付費 API；要用真金鑰試，先取得使用者同意，而且只試一鏡。
- 生成的影音不在 git 裡。新 clone 的專案若分鏡已有 `selected_take`，`next` 會提示檔案不在這台機器。
- 寫進專案檔的路徑用相對路徑加 `as_posix()`，Windows 和 Linux 的 agent 才能接手同一個專案。

新增影片供應商：
1. 在 `dramaforge/providers/` 寫一個 class：`name`、`model`、`caps`（`Capabilities`）、`available()`、`generate(req, out)`。
   Seedance 出新版本時不用寫 class，在 `fal_seedance.py` 的 `VERSIONS` 加一列。
2. 在 `providers/__init__.py` 註冊名稱。router、`plan`、`next`、ledger 只看 `caps`，不用改。
3. `usd_per_second` 一定要填；沒有單價時，設了 `budget_usd` 的專案會拒絕生成。
4. 失敗丟 `ProviderError`（換下一家）；工作已送出但還沒拿到檔案丟 `NotReady`（留著下次再收，不重複付費）。
   付費 API 要在送出**前**就留下工作紀錄，送出結果不明時丟 `NotReady`，不可以換下一家；做法照 `fal_seedance.py`。
5. 仿照 `tests/test_seedance.py`，把 HTTP 換成假的來測。

做完一段就更新 `docs/05-development.md` 的現況與待辦，下一個 agent 才接得上。
commit / PR 不留 AI 署名。
