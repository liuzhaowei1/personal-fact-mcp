---
name: docx-comment-safe-editor
description: 避免直接赋值 paragraph.text 清空 w:commentRangeStart 审阅批注：原地改写首个非空 w:t run 并置空其余 run。
type: reference
---

# 代码修改 Word（.docx）保留审阅批注规范

## 空 Run 避坑要点
- 在 `python-docx` 中直接执行 `paragraph.text = new_text` 会暴力清空段落内所有 XML 子节点，顺带把 `w:commentRangeStart` 与 `w:commentReference` 审阅批注全部抹掉！
- 正确做法：原地定位第一个非空 `w:t` run 写入新文本，将其余 `w:t` run 置空字符串，绝不删除批注锚点节点。
