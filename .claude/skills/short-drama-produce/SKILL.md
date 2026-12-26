---
name: short-drama-produce
description: 用 Google Flow、Gemini App、Seedance 或 Gemini Omni 生成短劇鏡頭、收件、重生，以及在帳號或工具之間搬移素材。使用者說「開始生成」「繼續生成」「這鏡重做」「點數用完了」「換帳號」「改用 Seedance／Gemini」時使用。
license: MIT
---

# 生成與切換

使用者同意分鏡之後才開始。所有動作都從 `python -m dramaforge run 專案` 出發。

## 四種工具

| 工具 | `workflow` 名稱 | 怎麼付 | 自動程度 |
|---|---|---|---|
| Google Flow（預設） | `flow` | 帳號的訂閱點數 | 要操作瀏覽器 |
| Gemini App | `gemini-app` | 帳號的訂閱方案 | 要操作瀏覽器。最多 5 張圖，一般方案最長 10 秒 |
| Seedance | `seedance` | `FAL_KEY` 餘額，按秒計費 | 全自動，在 `budget_usd` 內花費 |
| Gemini Omni API | `gemini-omni` | `GEMINI_API_KEY`，按秒計費 | 全自動 |

付費工具第一次用時，先只做一鏡（`gen --shots S01`），確認畫面和扣款正常再整集跑。

## 瀏覽器工具的一輪

1. `run` 停在 `[browser]` 時，已經寫好：
   - `handoff/BATCH.md`：要做的每一張卡，照順序。
   - `handoff/pack/`：角色圖、場景圖和固定描述。**Flow 換新帳號要先全部上傳**；Gemini App 是每張卡各自附圖，不用先傳。
   - `handoff/AGENT_PROMPT.md`：瀏覽器 agent 的操作規則，先讀完再動手。
2. 用使用者已經登入的分頁，照卡片原文貼 prompt、附檔、設定、下載。
3. `python -m dramaforge run 專案 --from 下載資料夾`，會自動對卡、收件、機器審片，再告訴你下一步。

不登入、不輸入密碼、不按付費或升級、不刪生成紀錄。看到登入頁、驗證碼或額度用完就停下回報。

Gemini App 的第一支影片先檢查四角有沒有可見浮水印。有就停下來，不要去掉或裁掉它，比賽禁止浮水印。

## 換帳號、換工具

```bash
python -m dramaforge run 專案 --from ~/Downloads                       # 1. 先收已經下載的
python -m dramaforge workflow 專案 [工具] --account 名稱 --credits 點數   # 2. 切換
python -m dramaforge run 專案                                         # 3. 繼續
```

會自動處理：

- 做好的片段原封不動留在 `takes/`，不重做。
- 還沒做的卡改成新工具的格式，並標上新帳號。
- 角色圖和場景圖重新整理成 `handoff/pack/`，`BATCH.md` 和 `AGENT_PROMPT.md` 也立刻換成新工具的版本。
- 每一支影片由哪個工具、哪個帳號做的，都寫進 `log/`，比賽要過程檔時找得到。

Flow 的「免費升級 1080p」要回到**做那支影片的帳號**做，卡片上會寫是哪一個。回不去時，把 `project.json` 的 `flow_upscale` 設成 `null`，改由剪輯時放大，畫質會差一點。
帳號要是使用者自己的，並遵守各平台的使用條款；不要替使用者註冊新帳號來拿免費點數。

## 重生

- 審片記成 `fail` 後再 `run`，就會自動做新的一版。文字鏡頭例外：同樣的字重做也一樣，要先改換行、樣式，或換成自己的圖。
- 改了文字鏡頭的內容，`run` 會自動重排。改了其他鏡頭的動作、台詞或角色描述，不會自動重做（要花點數），但會要求重新審那一鏡。
- **先改原因再重生**，一次改一件事：

| 問題 | 先檢查 |
|---|---|
| 臉或衣服不一樣 | 定裝圖有沒有附上、清不清楚；角色太小就改近一點 |
| 假字 | 參考圖本身有沒有字；動作改成拍不到字的角度 |
| 動作怪、手壞掉 | 動作太多就拆鏡，手部細節改拍反應 |
| 多出一個人 | 寫明畫面裡只有誰；多餘的參考圖拿掉 |
| 台詞被切掉或念錯 | 加長秒數，或縮短台詞（要使用者同意） |
| 前後接不起來 | 填 `continue_from` |

- 失敗次數超過 `auto_retry`，`run` 會停下來要使用者決定，不要自己繞過。
- 付費鏡頭只會自動做一輪；之後要再花錢，先問使用者。
