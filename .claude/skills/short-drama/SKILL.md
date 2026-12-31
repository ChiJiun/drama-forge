---
name: short-drama
description: 台灣直式短劇的總控流程：收到劇本後，一路做到剪輯好、規格合格的成片。使用者說「這是劇本，幫我做成影片」「把劇本轉成分鏡」「繼續做這部短劇」「下一步是什麼」「換帳號」「改用 Seedance」「改用 Gemini」時使用。會視步驟帶入其他 short-drama-* skill。
license: MIT
---

# 短劇總控

使用者只要做三件事：交劇本、看一次分鏡、看一次成片。其他由你做完，中間不要逐步回報。

## 流程

| 步驟 | 誰做 | 用什麼 | 做完的樣子 |
|---|---|---|---|
| 1. 寫劇本 | 編劇 | `short-drama-write` | `script-writer.md` 格式的稿；任何格式的原稿也收 |
| 2. 審劇本 | 沒參與寫稿的 subagent | `short-drama-review` | 沒有「必修」 |
| 3. 拆分鏡 | 你 | `short-drama-storyboard` | `script-template.md` 格式的分鏡稿，`import` 成功 |
| 4. 定裝圖、場景圖、2K 首影格 | 你 | `short-drama-art` | 角色與場景無假字；關鍵鏡先出 2K 劇照首影格（`first_frame` + `i2v`） |
| 5. 確認視覺分鏡板＋0 點數動態分鏡 | **使用者** | `board.html`＋`dramaforge animatic`（0 點數有聲 90 秒試看片） | **未看過 0 點數動態試看片不開 Flow 扣點生片**；確認滿意才 `approve` |
| 6. 生成 | 你 | `short-drama-produce` | 關鍵鏡 `720p`＋活背景 `env_motion`＋多抽挑最好，每一鏡都有選好的版本 |
| 7. 審片 | 沒寫 prompt 的 subagent | `short-drama-review` | 每一鏡都有 pass（含背景流動度、道具潔淨度、原生對白聽審與 `spoken_text` 校正） |
| 8. 剪輯 | 你 | `short-drama-edit` | 雙軌音訊＋合法 BGM＋調色／底噪／J·L-Cut＋`spec: OK` |
| 9. 確認成片 | **使用者** | 從頭看完並聽完 | 使用者同意後 `approve --final` |

## 收到劇本時

1. 先看是哪一種：
   - 已經有分鏡表（`script-template.md` 格式）：直接到第 3 步的 `import`。
   - 編劇稿或任何格式的原稿：台詞一字不改，由你拆分鏡。
2. 缺的資料**一次問完**，只問會改變故事或會花錢的事：角色長相、結局、花費上限（用 Flow 是點數上限，沒有這個數字 `import` 不會過）。鏡位、秒數、音效由你決定。
3. 用 `python -m dramaforge import 專案資料夾 分鏡.md` 建立專案。
4. 之後都用同一個指令往下走：

```bash
python -m dramaforge run 專案資料夾                          # 自動做到需要人的地方才停
python -m dramaforge run 專案資料夾 --from ~/Downloads       # 先收下載好的檔案，再往下做
```

## `run` 停下來時

| 標記 | 意思 | 你要做的 |
|---|---|---|
| `[browser]` | 要在 Flow 或 Gemini App 生成 | 照 `short-drama-produce` 做完 `handoff/BATCH.md`，再 `run --from 下載資料夾` |
| `[review]` | 有片段還沒看過 | 照 `short-drama-review` 看圖並記錄，再 `run` |
| `[human]` | 要使用者決定 | 把內容整理成一個問題問使用者 |
| `error:` | 指令失敗 | 停下來回報。**不要重跑同一個付費指令** |
| `nothing to do` | 全部完成 | 交件前檢查見 `short-drama-edit` |

`approve` 只有在使用者真的說同意之後才能跑，不可以替使用者按。

## 換帳號或換工具

素材都在這台電腦，所以切換只要一個指令，接著再 `run`：

```bash
python -m dramaforge workflow 專案資料夾 --account 帳號B --credits 1000   # 換 Flow 帳號
python -m dramaforge workflow 專案資料夾 gemini-app                      # 改用 Gemini App
python -m dramaforge workflow 專案資料夾 seedance --budget 15            # 改用 Seedance（按秒收費），整部最多 15 美元
```

- 做好的片段留著用，沒做完的工作卡會自動改給新工具。
- **先收再切**：已經下載的影片先 `run --from` 收進來，來源紀錄才不會記錯。
- 換到付費工具前先問使用者整部最多花多少，填在 `--budget`。沒填的話 `run` 會停下來問。
- 只有使用者能決定切換，也只有使用者能登入。`--account` 只是好認的名稱，不要填信箱或密碼。
- 同一集中途換工具，臉和色調可能會跑掉。能撐到一集做完再換最好。

## 精品品質核心原則（必守）

- **先圖後片（Keyframe-First）**：定裝圖與場景圖是用來先在 Flow 圖片模式（Nano Banana 3，0 點數）產出 **2K 電影感首影格**，再切 `kind: "i2v"`（Frames to Video）動畫化；不要全程把四面圖＋空景硬丟 `ref2v`，容易產生貼圖浮空感。
- **關鍵鏡 `720p` 分級**：開頭前 3 秒鉤子、情緒高潮特寫、片尾懸念這 4–6 鏡，在分鏡 JSON 填 `"resolution": "720p"`；過場鏡頭用 `360p`＋免費升級，兼顧點數與畫質。
- **雙軌音訊＋`spoken_text` 防呆**：螢幕內張嘴說話一律用 `mode: "native"`（影片模型原生對白，嘴型自然），遇多音字／數字念歪時改填 `spoken_text` 同音替換，**不改原始字幕 `text`**；畫外音／系統廣播才用 `mode: "vo"`（TTS）。
- **配樂與字卡節奏**：每集必配合法授權 BGM，靜態字卡不超過 3 張（≤ 12% 片長）。

## 分工

- 審劇本和審片交給新的 subagent，只給它檔案和要求，不要說你覺得哪裡沒問題。
- 一次只有一個 agent 跑 `gen` 或 `run`。
- 三集可以同時拆分鏡，但生成要一集一集來。
