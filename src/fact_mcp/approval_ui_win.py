"""Cross-Platform Desktop Tkinter Diff Approval Floating Window (Plan A).

Invoked directly on native Windows / macOS / Linux desktops, or from WSL via
the Windows long-poll daemon (`approval_daemon_win.py`):
  pythonw.exe approval_ui_win.py <req_json_path> <res_json_path>

Pure Python 3.10+ standard library only (tkinter, ctypes, json, pathlib, sys).
"""
from __future__ import annotations

import ctypes
import json
import pathlib
import sys
import tkinter as tk
from tkinter import ttk


def _enable_high_dpi() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def run_dialog(req_path: pathlib.Path, res_path: pathlib.Path) -> None:
    _enable_high_dpi()
    req = json.loads(req_path.read_text(encoding="utf-8"))

    client_id = str(req.get("client_id", "unknown"))
    action = str(req.get("action", "update")).upper()
    target = str(req.get("target", ""))
    summary = str(req.get("summary", ""))
    proposal_id = str(req.get("proposal_id", ""))
    diff_text = str(req.get("diff_text", ""))
    index_diff_text = str(req.get("index_diff_text", ""))
    warnings: list[str] = list(req.get("warnings") or [])

    result: dict[str, object] = {
        "approved": False,
        "feedback": "用户关闭审批窗口（未批准）",
    }

    root = tk.Tk()
    root.title(f"MCP 记忆写入审批 — {target}.md")
    root.configure(bg="#f8fafc")

    try:
        root.attributes("-topmost", True)
    except tk.TclError:
        pass

    try:
        scale = max(1.0, min(2.5, root.winfo_fpixels("1i") / 96.0))
    except Exception:
        scale = 1.0
    sw = root.winfo_screenwidth()
    sh = root.winfo_screenheight()
    width = min(int(940 * scale), int(sw * 0.85))
    height = min(int(720 * scale), int(sh * 0.85))
    x = max(20, (sw - width) // 2)
    y = max(20, (sh - height) // 2)
    root.geometry(f"{width}x{height}+{x}+{y}")
    root.minsize(min(640, width), min(460, height))
    wrap_w = max(480, width - 60)

    # Header bar
    header = tk.Frame(root, bg="#0f172a", padx=16, pady=12)
    header.pack(side="top", fill="x")

    title_lbl = tk.Label(
        header,
        text=f"[{action}] {target}.md",
        font=("Microsoft YaHei UI", 13, "bold"),
        fg="#f8fafc",
        bg="#0f172a",
        anchor="w",
    )
    title_lbl.pack(fill="x")

    meta_parts = [f"客户端：{client_id}"]
    if proposal_id:
        meta_parts.append(f"提案号：{proposal_id}")
    meta_parts.append(f"摘要：{summary}")
    meta_lbl = tk.Label(
        header,
        text="   |   ".join(meta_parts),
        font=("Microsoft YaHei UI", 9),
        fg="#cbd5e1",
        bg="#0f172a",
        anchor="w",
        wraplength=wrap_w,
        justify="left",
    )
    meta_lbl.pack(fill="x", pady=(4, 0))

    # Audit status banner
    if warnings:
        warn_bg, warn_fg = "#fffbeb", "#92400e"
        warn_text = "⚠ 写前体检提醒：\n" + "\n".join(f"  • {w}" for w in warnings)
    else:
        warn_bg, warn_fg = "#ecfdf5", "#065f46"
        warn_text = "✓ 静态契约与门禁校验通过（已读写作规则 / YAML 合法 / UTF-8 + LF）"

    audit_frame = tk.Frame(
        root,
        bg=warn_bg,
        padx=14,
        pady=8,
        highlightbackground="#e2e8f0",
        highlightthickness=1,
    )
    audit_frame.pack(side="top", fill="x", padx=12, pady=(10, 6))
    tk.Label(
        audit_frame,
        text=warn_text,
        font=("Microsoft YaHei UI", 9),
        fg=warn_fg,
        bg=warn_bg,
        justify="left",
        anchor="w",
        wraplength=wrap_w,
    ).pack(fill="x")

    # Pack bottom feedback + action buttons BEFORE diff_container so they are never clipped at any DPI
    bottom = tk.Frame(root, bg="#f8fafc", padx=12, pady=10)
    bottom.pack(side="bottom", fill="x")

    tk.Label(
        bottom,
        text="审批备注 / 驳回修改意见（可选）：",
        font=("Microsoft YaHei UI", 9),
        fg="#475569",
        bg="#f8fafc",
        anchor="w",
    ).pack(fill="x")

    feedback_var = tk.StringVar(value="")
    fb_entry = tk.Entry(
        bottom,
        textvariable=feedback_var,
        font=("Microsoft YaHei UI", 10),
        relief="solid",
        bd=1,
    )
    fb_entry.pack(fill="x", pady=(4, 10), ipady=4)

    btn_row = tk.Frame(bottom, bg="#f8fafc")
    btn_row.pack(fill="x")

    tk.Label(
        btn_row,
        text="提示：Ctrl+滚轮缩放字号 | Ctrl+Enter 批准 | Esc 驳回",
        font=("Microsoft YaHei UI", 8),
        fg="#64748b",
        bg="#f8fafc",
    ).pack(side="left")

    def _finish(approved: bool, custom_feedback: str | None = None) -> None:
        fb = custom_feedback if custom_feedback is not None else feedback_var.get().strip()
        result["approved"] = bool(approved)
        if approved:
            result["feedback"] = fb or "用户已批准落盘"
        else:
            result["feedback"] = fb or "用户驳回（未填写具体原因）"
        root.quit()
        root.destroy()

    approve_btn = tk.Button(
        btn_row,
        text="✓ 批准落盘 (Ctrl+Enter)",
        font=("Microsoft YaHei UI", 10, "bold"),
        bg="#16a34a",
        fg="#ffffff",
        activebackground="#15803d",
        activeforeground="#ffffff",
        relief="flat",
        padx=16,
        pady=6,
        cursor="hand2",
        command=lambda: _finish(True),
    )
    approve_btn.pack(side="right", padx=(8, 0))

    reject_btn = tk.Button(
        btn_row,
        text="✕ 驳回修改 (Esc)",
        font=("Microsoft YaHei UI", 10),
        bg="#dc2626",
        fg="#ffffff",
        activebackground="#b91c1c",
        activeforeground="#ffffff",
        relief="flat",
        padx=14,
        pady=6,
        cursor="hand2",
        command=lambda: _finish(False),
    )
    reject_btn.pack(side="right")

    # Diff viewer area (packed last with expand=True so it flexibly fills remaining middle space)
    diff_container = tk.Frame(
        root,
        bg="#ffffff",
        highlightbackground="#cbd5e1",
        highlightthickness=1,
    )
    diff_container.pack(side="top", fill="both", expand=True, padx=12, pady=6)

    font_size = [10]
    diff_widget = tk.Text(
        diff_container,
        height=10,
        wrap="none",
        font=("Consolas", font_size[0]),
        bg="#ffffff",
        fg="#1e293b",
        relief="flat",
        padx=10,
        pady=8,
        undo=False,
    )
    y_scroll = ttk.Scrollbar(diff_container, orient="vertical", command=diff_widget.yview)
    x_scroll = ttk.Scrollbar(diff_container, orient="horizontal", command=diff_widget.xview)
    diff_widget.configure(yscrollcommand=y_scroll.set, xscrollcommand=x_scroll.set)

    y_scroll.pack(side="right", fill="y")
    x_scroll.pack(side="bottom", fill="x")
    diff_widget.pack(side="left", fill="both", expand=True)

    diff_widget.tag_configure("add", background="#dcfce7", foreground="#166534")
    diff_widget.tag_configure("del", background="#fee2e2", foreground="#991b1b")
    diff_widget.tag_configure(
        "hunk",
        background="#eff6ff",
        foreground="#1d4ed8",
        font=("Consolas", font_size[0], "bold"),
    )
    diff_widget.tag_configure(
        "hdr",
        background="#f1f5f9",
        foreground="#334155",
        font=("Consolas", font_size[0], "bold"),
    )
    diff_widget.tag_configure(
        "sep",
        background="#e2e8f0",
        foreground="#0f172a",
        font=("Microsoft YaHei UI", 9, "bold"),
    )

    full_diff = diff_text
    if index_diff_text:
        full_diff = f"{diff_text}\n\n=== 同步更新 INDEX.md ===\n{index_diff_text}"

    for line in full_diff.splitlines(keepends=True):
        if line.startswith("=== "):
            tag = "sep"
        elif line.startswith("+++") or line.startswith("---"):
            tag = "hdr"
        elif line.startswith("@@"):
            tag = "hunk"
        elif line.startswith("+"):
            tag = "add"
        elif line.startswith("-"):
            tag = "del"
        else:
            tag = ""
        if tag:
            diff_widget.insert("end", line, tag)
        else:
            diff_widget.insert("end", line)
    diff_widget.configure(state="disabled")

    def _on_ctrl_wheel(event: tk.Event) -> str:
        delta = 1 if event.delta > 0 else -1
        font_size[0] = max(8, min(22, font_size[0] + delta))
        diff_widget.configure(font=("Consolas", font_size[0]))
        diff_widget.tag_configure("hunk", font=("Consolas", font_size[0], "bold"))
        diff_widget.tag_configure("hdr", font=("Consolas", font_size[0], "bold"))
        return "break"

    diff_widget.bind("<Control-MouseWheel>", _on_ctrl_wheel)

    root.bind("<Control-Return>", lambda _e: _finish(True))
    root.bind("<Escape>", lambda _e: _finish(False))
    root.protocol("WM_DELETE_WINDOW", lambda: _finish(False, "用户关闭审批窗口（未批准）"))

    root.update_idletasks()
    root.deiconify()
    root.lift()
    try:
        root.focus_force()
    except tk.TclError:
        pass

    root.mainloop()

    res_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(2)
    run_dialog(pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]))
