---
name: tts-voice-quota-guide
description: 白板讲解视频选用 zh-cn-lecturer-05（1.05 倍速），并用 ffmpeg highpass + loudnorm 消除合成气口伪影。
type: reference
---

# 云端 TTS 音色选择与去伪影工艺

## 音色与后处理
- 白板课堂视频统一选用神经音色 `zh-cn-lecturer-05`（1.05 倍速），吐字清晰稳定。
- 合成音频统一过 `ffmpeg -af "highpass=f=80,loudnorm=I=-16:TP=-1.5"` 滤除低频呼吸声与电子伪影并拉平响度。
- 上游文本切分规范见 [[audio-script-segmenter]]。
