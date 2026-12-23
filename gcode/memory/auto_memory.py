from __future__ import annotations

from pathlib import Path
from typing import Any

from gcode.conversation import ConversationManager, Message
from gcode.memory.recall import in_memory_scope, scan_memory_files

USER_MEMORIES_RELPATH = ".gcode/memories.md"
PROJECT_MEMORIES_RELPATH = ".gcode/memories.md"

MEMORY_EXTRACTION_PROMPT = """\
你是一个记忆提取助手。分析下面的对话，提取值得长期记忆的信息，更新 memories.md。

分类规则：
- **用户偏好**：用户的编码习惯和风格要求（如缩进、命名规范、语言偏好）
- **纠正反馈**：用户明确指出的错误和正确做法
- **项目知识**：当前项目的具体技术信息（技术栈、目录结构、部署方式）
- **参考资料**：外部链接和文档地址

规则：
1. 已有相同含义的条目不要重复添加
2. 没有值得记忆的内容，该分类下留空（不要写任何条目，不要写占位符）
3. 每条记忆用一行 `- ` 开头，必须是具体内容，不要用 `...` 占位
4. 输出完整的 memories.md 内容，包含所有四个分类标题

输出格式（严格遵守，没有内容的分类下不写任何条目）：
### 用户偏好
- 用户偏好简洁代码风格

### 纠正反馈

### 项目知识
- 项目使用 PostgreSQL 15

### 参考资料

不要输出任何其他内容，不要调用任何工具。"""

_USER_LEVEL_HEADERS = {"用户偏好", "纠正反馈"}
_PROJECT_LEVEL_HEADERS = {"项目知识", "参考资料"}


class MemoryManager:
    def __init__(self, project_root: str) -> None:
        self._user_path = Path.home() / USER_MEMORIES_RELPATH
        self._project_path = Path(project_root) / PROJECT_MEMORIES_RELPATH
        self._last_extracted: Message | None = None


    @property
    def user_path(self) -> Path:
        return self._user_path


    @property
    def project_path(self) -> Path:
        return self._project_path

    @property
    def user_mem_dir(self) -> Path:
        """User-level memory directory (~/.gcode/memory/).

        This is where .md memory files with frontmatter (type user/feedback)
        live. Distinct from ``user_path`` which points at the flat
        ``memories.md`` file.
        """
        return self.user_path.parent / "memory"

    @property
    def project_mem_dir(self) -> Path:
        """Project-level memory directory (<project>/.gcode/memory/).

        This is where .md memory files with frontmatter (type
        project/reference) live. Distinct from ``project_path`` which
        points at the flat ``memories.md`` file.
        """
        return self._project_path.parent / "memory"

    def resident(self) -> str:
        """Only automatic user preferences and feedback stay in every request."""
        if not in_memory_scope(self.user_path, self.user_path.parent):
            return ""
        try:
            return self.user_path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            return ""

    def load(self) -> str:
        """Load the editable automatic files for extraction and /status."""
        sections = []
        for path in dict.fromkeys((self.user_path, self.project_path)):
            if path.exists() and in_memory_scope(path, path.parent):
                content = path.read_text(encoding="utf-8").strip()
                if content:
                    sections.append(content)
        return "\n\n".join(sections)

    async def extract(
        self,
        client: Any,
        conversation: ConversationManager,
        protocol: str,
    ) -> None:
        from gcode.tools.base import StreamEnd, TextDelta

        # A session change or compaction replaces the history. An offset alone
        # would skip messages in the new conversation.
        start = next(
            (i + 1 for i, msg in enumerate(conversation.history) if msg is self._last_extracted),
            0,
        )
        recent = conversation.history[start:]
        if not recent:
            return

        conv_lines: list[str] = []
        for msg in recent:
            if msg.role == "user" and msg.content and msg.origin in ("", "user"):
                conv_lines.append(f"用户: {msg.content}")
            elif msg.role == "assistant" and msg.content:
                conv_lines.append(f"助手: {msg.content}")

        if not conv_lines:
            return

        current_memories = self.load()
        prompt = (
            f"{MEMORY_EXTRACTION_PROMPT}\n\n"
            f"## 当前 memories.md\n"
            f"{current_memories if current_memories else '(空)'}\n\n"
            f"## 最近对话\n"
            f"{chr(10).join(conv_lines)}\n\n"
            f"请输出更新后的完整 memories.md 内容。"
        )

        extract_conv = ConversationManager()
        extract_conv.history = [Message(role="user", content=prompt)]

        collected = ""
        finish_reason = None
        try:
            async for event in client.stream(
                extract_conv, system="你是一个记忆提取助手。"
            ):
                if isinstance(event, TextDelta):
                    collected += event.text
                elif isinstance(event, StreamEnd):
                    finish_reason = event.stop_reason
        except Exception:
            return

        if finish_reason not in {"end_turn", "stop", "stop_sequence"}:
            return

        # A concurrent /memory clear or manual edit supersedes this snapshot.
        if collected.strip() and self.load() == current_memories:
            self._write_memories(collected.strip())
        self._last_extracted = recent[-1]

    def _write_memories(self, content: str) -> None:
        user_sections: list[str] = []
        project_sections: list[str] = []

        current_header = ""
        current_lines: list[str] = []

        for line in content.split("\n"):
            if line.startswith("### "):
                if current_header:
                    self._assign_section(
                        current_header, current_lines, user_sections, project_sections
                    )
                current_header = line
                current_lines = []
            else:
                current_lines.append(line)

        if current_header:
            self._assign_section(
                current_header, current_lines, user_sections, project_sections
            )

        for path, sections in (
            (self.user_path, user_sections),
            (self.project_path, project_sections),
        ):
            if sections and in_memory_scope(path, path.parent):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("\n".join(sections).strip() + "\n", encoding="utf-8")

    @staticmethod
    def _is_placeholder(line: str) -> bool:
        stripped = line.strip().lstrip("- ").strip()
        return stripped in {"", "...", "…", "无", "暂无", "N/A"}


    @staticmethod
    def _assign_section(
        header: str,
        lines: list[str],
        user_sections: list[str],
        project_sections: list[str],
    ) -> None:
        real_lines = [l for l in lines if l.strip().startswith("- ") and not MemoryManager._is_placeholder(l)]
        if not real_lines:
            return

        section_text = header + "\n" + "\n".join(real_lines)

        for keyword in _USER_LEVEL_HEADERS:
            if keyword in header:
                user_sections.append(section_text)
                return

        for keyword in _PROJECT_LEVEL_HEADERS:
            if keyword in header:
                project_sections.append(section_text)
                return


    def clear(self) -> None:
        for path in (self.user_path, self.project_path):
            if path.exists() and in_memory_scope(path, path.parent):
                path.write_text("", encoding="utf-8")

    def get_display_text(self) -> str:
        parts: list[str] = []
        for label, scope, path, directory in (
            ("用户级", "user", self.user_path, self.user_mem_dir),
            ("项目级", "project", self.project_path, self.project_mem_dir),
        ):
            if path.exists() and in_memory_scope(path, path.parent):
                content = path.read_text(encoding="utf-8").strip()
                if content:
                    parts.append(f"[{label}] {path}\n{content}")
            for header in scan_memory_files(directory, scope):
                parts.append(f"[{label}] {header.file_path}\n{header.description}")

        if not parts:
            return "当前没有任何自动记忆。"

        return "\n\n".join(parts)
