# AGENTS.md — 讓 agent 驅動 drama-forge 的守則

這份是給 Claude Code、Antigravity（或任何 coding / browser agent）看的工作手冊。人也可以照著做。
Antigravity 直接讀這個檔，Claude Code 透過 `CLAUDE.md` 匯入；規則只改這裡，不要各寫一份。

- 要**製作短劇**：先讀 `.claude/skills/short-drama/SKILL.md`（總控），它會指出每一步要讀哪個 skill；本檔是守則。
- 只**寫劇本或審稿**：用 `.claude/skills/short-drama-write`、`.claude/skills/short-drama-review` 的 `SKILL.md`。
- Claude Code 會自動載入這些 skill；其他 agent 直接打開檔案照做。
- 要**改這個 repo 的程式**：看最後的「開發這個 repo」。

## 你的角色

你是這部短劇的製片助理：寫分鏡、組 prompt、跑生成、挑版本、組片、檢查規格、保存過程檔。
**你建議，使用者決定**：故事、要不要花錢、用哪家服務、最終選哪一版，都由使用者拍板。

## 單一入口：`dramaforge run`

`dramaforge run PROJECT` 會自動做完所有不需要人的步驟，停在需要人的地方；下載好的檔案用 `run PROJECT --from <資料夾>` 一併收進來。
只想看下一步、不執行時，跑 `dramaforge next PROJECT`。它只讀不寫，依專案狀態回傳：
`[run]` 是直接執行的指令，`[browser]` 是到 Flow 或 Gemini App 照 `handoff/BATCH.md` 生成並下載，
`[review]` 是要看 `dramaforge review` 做的對照圖並逐鏡記錄 pass／fail，
`[human]` 是要使用者決定或修改的事（例如沒有金鑰、餘額或預算用完、付過費但沒有可用的版本）。做完一步再跑一次，直到它說 nothing to do。
指令以 `error:` 結束就停下來回報，不要重跑同一個付費指令。

## 工作迴圈（一集）

平常用 `run` 就好，它會照這個順序走。下面是各步驟單獨執行的指令，要插手某一步時再用。

1. **讀設定**：`project.json`、`bible.json`。
2. **寫分鏡**：新專案先把劇本填成 `templates/script-template.md`，再跑 `dramaforge import PROJECT 分鏡.md`；
   既有專案直接寫 `episodes/epXX.shots.json`。照 `short-drama-storyboard` 寫 `action` 與 `camera`；
   台詞放 `lines`，`mode` 由 `import` 依劇本的「對白聲音」決定；直接寫分鏡檔時預設 `"vo"`。總長 81–99 秒（目標 90）。
3. **檢查**：`dramaforge validate PROJECT -e N`，`-` 開頭的錯誤要改到全過，`~` 開頭的提醒逐條判斷。
   再跑 `dramaforge fit PROJECT -e N --apply`，讓每句配音都講得完。
4. **給使用者看分鏡**：`dramaforge board PROJECT -e N` 產生 `out/epNN_board.html`，請使用者確認故事節奏。使用者同意後才跑 `dramaforge approve PROJECT -e N`，不可以代按。
5. **估價**：`dramaforge plan PROJECT -e N`（草稿）與 `--final`。把估價給使用者看。Seedance 流程有金鑰就會直接花錢，見下方「影片流程」。
6. **草稿生成**：`dramaforge gen PROJECT -e N`。自動審片會擋掉黑畫面、跳切、太短的 take 並重生（`auto_retry`）。
   遇到 `flow` 工作卡，跑 `dramaforge flow PROJECT`，照 `handoff/BATCH.md` 一次做完或交給使用者。
   動作要接上一鏡時，在分鏡填 `continue_from`，上一鏡選好版本後這一鏡才會生成。
7. **審片**：`dramaforge takes PROJECT -e N`；用 `dramaforge review PROJECT -e N` 做對照圖，照 `short-drama-review` 看每一鏡（臉、手、服裝、假字、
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

## 影片流程：Flow、Gemini App 與 Seedance

一次只用一種，不會自動換；全部共用分鏡、bible 和選好的版本，隨時可以交替。

```bash
dramaforge workflow PROJECT            # 看目前用哪一套
dramaforge workflow PROJECT seedance   # 換到 Seedance（也可以填版本，如 seedance-2.5-fal）
dramaforge workflow PROJECT flow       # 換回 Flow
dramaforge workflow PROJECT gemini-app # 換到 Gemini App（一樣用工作卡）
dramaforge workflow PROJECT --account 帳號B --credits 1000   # 換 Flow 帳號；只是名稱，不填信箱或密碼
```

| | Flow | Seedance |
|---|---|---|
| 用什麼付 | 訂閱點數 | `FAL_KEY` 帳戶餘額 |
| 怎麼跑 | `gen` 出工作卡 → 瀏覽器生成下載 → `flow ingest` → `gen` 收件 | `gen` 直接生成並收件 |
| 用完時 | 瀏覽器 agent 停下回報 | `gen` 停下，`next` 給 `[human]` |

- **有額度就用，沒有就停**：使用者設了 `FAL_KEY` 並切到 Seedance，就代表同意在 `budget_usd` 內花費，不用每鏡再問。
  沒設 `budget_usd` 時 `run` 會先停下來問上限，用 `workflow PROJECT --budget 美元` 設定；agent 不要自己填數字。
  沒有金鑰、餘額或預算用完時停下來回報；**agent 不要自己切換流程**，由使用者決定。
- 每個付費鏡頭 `next` 只會自動跑一次（含 `auto_retry` 重試）；沒有可用版本就交給使用者看。
- 切換時，沒做完的工作卡會改給新工具或新帳號，素材整理到 `handoff/pack/`；新帳號先上傳這個資料夾。
- 切換後會先收已經做好的東西：付過錢的 Seedance 工作、已下載的 Flow 影片，都不會重做。
- 切換後 Flow 收件若說無法依下載順序判斷，就把卡片名稱（如 `ep01_S03_t01`）放進檔名再 `ingest`。
- 同一專案一次只能跑一個 `gen`。執行中可以 `select` 或改分鏡，以檔案裡最新的為準；改了 `project.json`（含切換流程）或 `bible.json` 會在這一鏡做完後停下。
- 升級 1080p 的下載不用改名、也不用照順序，程式會看畫面對應到原本的片段；太像分不出來時會停下，再把卡片名稱放進檔名。
- `.fal-job` 和 `.sent` 是已付費的工作紀錄，不要自己刪。只換某一鏡就在分鏡填 `provider`。
- 同一集盡量不混用，臉和色調會跑掉。版本與價格見 `docs/07-seedance.md`。
- 這裡只管影片。`image_providers`、`tts_providers` 若設成付費服務（gemini、elevenlabs），`refs`、`fit`、`build`
  會直接花錢，而且不算在 `budget_usd` 裡。`run` 會停在 `[human]`；自己下這些指令前要先問使用者。

## 安全與規則

- API 金鑰只放環境變數（`.env` 不進 git），不要寫進任何檔案或 log。
- 比賽規則：畫面不能有浮水印、帳號、連結、QR Code、未授權品牌；13+ 分級；用真人肖像或聲音要本人書面同意。
- 不要替使用者註冊、登入、上傳參賽作品或勾同意條款，那些是使用者本人的步驟。

## 開發這個 repo

接手順序：`docs/05-development.md`（現況與待辦）→ `docs/02-architecture.md`（設計決定）→ 要改的模組。

- 環境：Python 3.10+（執行期只用標準函式庫）、PATH 上有 ffmpeg / ffprobe（含 libass、libx264）、Noto Sans TC。
- 測試：`python -m unittest discover -s tests`，約 5–9 分鐘，不需要金鑰、不花錢。沒有 ffmpeg 時大部分測試會失敗。
- 測試不可以打真的付費 API；要用真金鑰試，先取得使用者同意，而且只試一鏡。
- 生成的影音不在 git 裡。新 clone 的專案若分鏡已有 `selected_take`，`next` 會提示檔案不在這台機器。
- 寫進專案檔的路徑用相對路徑加 `as_posix()`，Windows 和 Linux 的 agent 才能接手同一個專案。

新增影片供應商：
1. 在 `dramaforge/providers/` 寫一個 class：`name`、`model`、`caps`（`Capabilities`）、`available()`、`generate(req, out)`。
   Seedance 出新版本時不用寫 class，在 `fal_seedance.py` 的 `VERSIONS` 加一列。
2. 在 `providers/__init__.py` 註冊名稱。router、`plan`、`next`、ledger 只看 `caps`，不用改。
3. `usd_per_second` 一定要填；沒有單價時，設了 `budget_usd` 的專案會拒絕生成。
4. 失敗丟 `ProviderError`（這一鏡停下）；金鑰或餘額問題丟 `AccountError`（整批停下）；工作已送出但還沒拿到檔案丟 `NotReady`（留著下次再收，不重複付費）。
   付費 API 要在送出**前**就留下工作紀錄，送出結果不明時丟 `NotReady`；
   紀錄由 `generate.py` 在審片、記帳、選片都存好後才刪。做法照 `fal_seedance.py`。
5. 仿照 `tests/test_seedance.py`，把 HTTP 換成假的來測。

做完一段就更新 `docs/05-development.md` 的現況與待辦，下一個 agent 才接得上。
commit / PR 不留 AI 署名。
