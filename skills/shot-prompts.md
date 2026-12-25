# Skill：寫鏡頭 prompt

prompts.py 會自動把「景別、運鏡、場景描述、角色固定描述段、動作、聲音、風格、避免事項」組成一段 prompt。
你在分鏡裡只需要寫好 `action`、`camera`、`sfx`。

## action（英文為主，效果較穩）
- 一句話只寫**一個**清楚的動作，主詞用角色名或 "the figure"。
- 寫看得到的東西，不寫心理：用 "Azhe's eyes widen" 而不是 "Azhe is scared"。
- 3–4 秒的鏡頭只放一個動作；動作多就拆鏡。
- 恐怖感靠光線、距離、聲音，不靠血腥（13+）。

## camera
- 用片場用語：static / slow push-in / handheld / whip pan / tracking low angle / top-down / macro rack focus。
- 直式畫面：人物置中偏上，頭頂留一點空間，下方三分之一要留給字幕。

## sfx
- 寫環境音與音效，不寫台詞：rain, fridge hum, door chime distorted, heartbeat。

## 台詞
- 預設 `mode: "vo"`（TTS 配音，畫面上沒人開口）。
- 必須看到嘴動的鏡頭才用 `mode: "native"`，並準備多試幾次。
- 手寫字、守則、手機訊息用 `mode: "caption"`。
