---
name: short-drama-edit
description: 短劇剪輯、字幕、混音、成片檢查與比賽交件準備。使用者說「剪成一集」「字幕有錯」「節奏太慢」「成片檢查」「準備交件」時使用。
license: MIT
---

# 剪輯與交件

`run` 會自動串接、裁成 1080×1920、24 fps、混音、燒字幕並檢查規格，輸出 `out/epNN_final.mp4`。這份寫的是機器不會判斷的部分。

## 剪之前

- 每一鏡都要有選好而且看過的版本。
- 片段開頭有呆站，用 `select 專案 -e N S03 t01 --trim 0.5` 從 0.5 秒開始用。片段要比鏡頭長才裁得了；已經升級過的會自動用 1080p 那一份。不夠長時，`select` 和 `build` 會提醒鏡尾有幾秒是定格。
- 太長就先縮沒有新資訊的鏡頭，不要縮重話之後的反應。
- 改秒數就改分鏡檔的 `duration`，整集仍要在 81–99 秒。

## 聲音

- **先跑自動 QA 再人工聽審**：`python -m dramaforge qa 專案 -e N --backend heuristic` 會自動抓出無聲原生對白（`< -50 dB`）與尾音疑似切字（最後 0.15 秒 `> -24 dB`）；加上 `--asr` 可比對中文字幕準確率，`--apply` 會自動把未過關版本取消選用。
- **影片模型講的台詞（`native`）**：字幕照劇本，聲音要有人聽過才算數。你聽不到聲音，就寫「聲音未檢查」。
- **每個角色從頭到尾同一個聲音**：聽起來像換人，就重生那一鏡，或整個角色改用配音。若中文多音字或數字念歪，先改台詞寫法（阿拉伯數字改中文、長句加逗號氣口）再重生；或改用內建免費台灣國語 `edge-tts` provider（`pip install edge-tts`，預設 `zh-TW-HsiaoChenNeural`／`male`=`zh-TW-YunJheNeural`／`system`=`zh-TW-HsiaoYuNeural`，免顯卡免 API Key）或付費 `elevenlabs`。
- **逐鏡音效（`sfx_cues`）與多段配樂（`bgm_segments`）**：
  - 可在各鏡頭填 `sfx_cues` 套用 8 種內建免費程序化音效（`preset:ding`、`chime`、`buzz`、`whoosh`、`impact`、`glitch`、`heartbeat`、`click`）或自備音效檔。
  - 可在分鏡檔填 `bgm` 或多段 `bgm_segments`（依起訖鏡頭切換曲目與音量，並在反轉／吐槽字卡前填 `"track": "silence"` 製造 0.5–1 秒抽空留白）；有台詞時預設會自動側鏈壓低音量。
- **音樂版權紅線**：嚴禁直接從紅果短劇、抖音、商用影視平台或未授權網站擷取 BGM。所有配樂必須為合法可商用／免版稅來源（CC0、Pixabay Music、YouTube Audio Library、或具商用授權之 AI 配樂），放進專案後務必記下授權來源與網址以供比賽申報。

## 看成片

先自己抽影格看，再請使用者從頭看完並聽完：

1. 前 3 秒看得懂有事發生；結尾停在懸念。
2. 字幕沒有錯字、沒有擋到臉或文字鏡頭，斷行沒有切開詞。
3. 相鄰兩鏡的光線、服裝和站位接得起來。
4. 揭曉和重話之後，反應有留夠。
5. 沒有假字、浮水印、真實品牌、帳號、網址、QR Code。

有問題只修那一鏡：`review 專案 -e N S08 fail --note "原因"`，再 `run`，會重生、重剪。
使用者同意後才跑 `python -m dramaforge approve 專案 -e N --final`。成片之後又重剪，就要再看一次。

## 交件前

規則以 `docs/06-contest-rules.md` 和官網公告為準。

- [ ] 第 1–3 集都完成，`python -m dramaforge check 影片 專案` 顯示 OK
- [ ] 三集連著看，角色外型和聲音一致
- [ ] `python -m dramaforge ledger 專案` 列出的工具，全部寫進作品申報表；程式排版的文字鏡頭和字型也要寫
- [ ] 音樂、字型的授權來源記好了
- [ ] `python -m dramaforge archive 專案` 打包過程檔

註冊、上傳作品和勾同意條款由使用者本人做。
