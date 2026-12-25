# 04 技術 PoC：能不能做到 Flova 這類平台的水準

## 要證明什麼

Flova 這類 agent 平台的賣點是：角色在整集裡長得一樣、鏡頭接得上、對白能對嘴、節奏和組片一條龍。
PoC 用一段 6 鏡、21.5 秒的試拍（`examples/poc`），逐項量測 drama-forge + Google Flow 能不能做到同樣水準，
並且算清楚要花多少 Flow 額度和多少手動時間。

| # | 基準 | 試拍裡的哪一鏡 | 怎麼量 |
|---|---|---|---|
| 1 | 角色一致性 | 阿哲出現在 P01、P02、P05、P06（中景、特寫、兩人同框、過肩）；月嬸在 P04–P06 | 報告把定裝圖和每鏡畫面並排，人工 1–5 分 |
| 2 | 鏡頭接續 | P05 `continue_from` P04 | 剪點前後兩格的 SSIM（自動）＋播放目測 |
| 3 | 口型 | P02 用 Omni Flash 原生中文對白 | 台詞期間 6 格嘴型、音量（自動）＋聽口音 |
| 4 | 節奏 | P03 字卡、P06 配音 | 台詞是否超出鏡頭（自動）、總長 vs 目標 |
| 5 | 速度與成本 | 全部 | 生成次數、自動審片擋下次數、Flow 點數、工作卡到收件時間、組片秒數（自動） |
| 6 | 規格 | 成片 | H.264、1080×1920、24 fps（自動） |

## 流程與額度

| 階段 | 在 Flow 做什麼 | 額度 |
|---|---|---|
| 1 定裝圖 | 3 張生圖（阿哲、月嬸各一張轉面定裝圖，便利商店場景一張） | Flow 說明頁沒列生圖點數，做之前在 Flow 設定看 |
| 2 鏡頭 | 5 支 360p 影片（P01–P04、P06），3–4 秒 | 約 19 點 |
| 3 接續鏡頭 | P05（用 P04 最後一格當首影格） | 約 4 點 |
| 重生 | 不滿意的鏡頭重做，預估每鏡多 1 次 | 約 23 點 |
| 升級 | 選定的 6 鏡升 1080p | 0 點（10 秒內免費） |
| 對照（可選） | P02 改用 720p 再生一次，比較畫質 | 12 點 |

合計約 46–60 點，Google AI Pro 每天的 50 點加每月 1,000 點綽綽有餘。

## 指令

```bash
cp -r examples/poc mypoc
python -m dramaforge refs mypoc && python -m dramaforge flow mypoc    # 階段 1 工作卡
python -m dramaforge flow mypoc ingest --from ~/Downloads && python -m dramaforge refs mypoc
python -m dramaforge gen mypoc && python -m dramaforge flow mypoc     # 階段 2 工作卡
python -m dramaforge flow mypoc ingest --from ~/Downloads && python -m dramaforge gen mypoc   # 收件，並產生 P05 工作卡
python -m dramaforge flow mypoc                                       # 階段 3
python -m dramaforge flow mypoc ingest --from ~/Downloads && python -m dramaforge gen mypoc
python -m dramaforge flow mypoc upscale && python -m dramaforge flow mypoc   # 可選：免費升級
python -m dramaforge poc mypoc                                        # out/poc_report.html、poc_metrics.json
```

填 `SCORECARD.md`，依表下方的規則決定能不能開拍三集。
