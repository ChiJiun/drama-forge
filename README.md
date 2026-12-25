# drama-forge

模仿 [Flova](https://flova.ai/docs/en/How_Flova_Works) 的 agent 式 AI 短劇製作流程，
為「金魚AI短劇大獎賽」的直式短劇（9:16、1080×1920、24 fps、燒錄繁中字幕、每集 81–99 秒）設計。

**劇本 → 分鏡 JSON → 角色／場景參考庫 → 逐鏡頭生成（自動挑供應商、失敗換下一家）→ 審片選版 → TTS 配音與字幕 → ffmpeg 組片 → 規格檢查 → 過程檔封存**

- 純 Python 標準函式庫 + ffmpeg，沒有金鑰也能用離線 mock 跑完整集。
- 供應商是可替換的 adapter：Gemini Omni Flash 1.2（Gemini API）、Seedance 2.0（fal.ai）、
  Google Flow（工作卡交接給瀏覽器 agent）、Gemini TTS、ElevenLabs。
- 自動審片：長度、9:16、黑畫面、鏡頭內跳切擋下並重生；畫面定格會提醒。
- 鏡頭接續：分鏡填 `continue_from`，自動取上一鏡剪點那一格當首影格，動作與光線接得上。
- `validate` 會提醒：參考圖缺檔、超過 Omni／Flow 每角色 3 張或 2 個角色的上限、禁用品牌字、特寫卻用配音（嘴不會動）。
- 預算上限：`project.json` 的 `budget_usd` 會在下一次生成會超過時直接停下，不會多花。
- 每次生成都寫進 `log/ledger.jsonl` 與 `log/prompt_log.csv`（含 sha256、估計費用、是否採用），
  比賽要求交過程檔時直接 `archive`。

## 快速開始

```bash
# 需求：Python 3.10+、ffmpeg（含 libass、libx264）、中文字型（建議 Noto Sans TC）
cp -r examples/demo myshow
python -m dramaforge validate myshow
python -m dramaforge refs myshow           # 定裝圖（mock 會產生色塊佔位）
python -m dramaforge fit myshow -e 1 --apply  # 依配音長度自動拉長鏡頭
python -m dramaforge plan myshow -e 1      # 每鏡用哪家、估價
python -m dramaforge board myshow -e 1     # 分鏡審核頁 out/ep01_board.html（給人確認）
python -m dramaforge gen myshow -e 1       # 逐鏡生成，自動審片、不合格自動重生
python -m dramaforge flow myshow           # 用 Google Flow 時：工作卡總表 handoff/BATCH.md
python -m dramaforge build myshow -e 1     # 配音、字幕、混音、輸出 out/ep01_final.mp4
python -m dramaforge check myshow/out/ep01_final.mp4 myshow
python -m dramaforge archive myshow        # 過程檔 zip
```

示範專案 `examples/demo` 是第 1 集〈第一條〉24 鏡、88.5 秒的分鏡（取自參賽計畫裡的方向 A，只是範例，
故事還沒定）。用 mock 跑完約 40 秒，輸出通過規格檢查。

## 換成真的服務

1. `cp .env.example .env`，填你要用的金鑰，`set -a; . ./.env; set +a`。
2. `pip install google-genai`（用 Gemini 才需要）。
3. 改 `project.json`：

```jsonc
"video_providers": ["gemini-omni", "seedance-fal"],  // 依序嘗試；或加入 "flow" 用訂閱額度
"image_providers": ["gemini-image"],
"tts_providers": ["gemini-tts"],
"route_strategy": "order",          // 或 "cheapest"
"draft_resolution": "360p", "final_resolution": "720p",
"prices": {"seedance-fal:720p": 0.2}  // 沒有內建單價的服務，自己填每秒美元給 plan 估算
```

4. `bible.json` 每個角色填 `voice`，例如 `{"provider": "gemini-tts", "voice": "Kore"}`。
5. `python -m dramaforge providers myshow` 確認顯示 `ready`，先用 `gen --shots S01` 試一鏡。

Gemini 與 fal 的 adapter 依官方文件寫成，**還沒用真金鑰驗證**，第一次用請先試單鏡。

## 文件

- [docs/01-platform-survey.md](docs/01-platform-survey.md)：Flova 運作方式、各家影片／圖片／配音服務比較與選擇
- [docs/02-architecture.md](docs/02-architecture.md)：架構、分鏡 schema、和 Flova 的對應、預算估算
- [docs/03-google-flow-agent.md](docs/03-google-flow-agent.md)：Google Flow 沒有 API 時，agent 怎麼接
- [AGENTS.md](AGENTS.md)：給 Claude Code 等 agent 的工作守則
- [skills/](skills/)：可重用的 prompt 寫法、定裝圖、審片清單

## 專案資料夾

```
myshow/
  project.json  bible.json
  episodes/ep01.shots.json
  refs/                 定裝圖、場景圖、首影格
  takes/ep01/S03/       t01.mp4 + t01.json（每一版都留）
  audio/ep01/           TTS
  build/ep01/           正規化片段、subs.ass/srt、vo.wav（可匯入剪映精修）
  handoff/              Google Flow 工作卡、inbox/
  out/                  ep01_final.mp4、過程檔 zip
  log/ledger.jsonl  log/prompt_log.csv
```

## 測試

```bash
python -m unittest discover -s tests -v
```
