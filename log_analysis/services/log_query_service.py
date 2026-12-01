"""
结构化日志查询服务（Phase 2 — 接口一）。

职责：
    1. 把 LogQuery 中的结构化字段 **确定性** 拼成 CloudWatch Logs Insights Pipeline；
    2. 调用 LogRepository.query_logs 执行查询；
    3. 将 Repository 抛出的 QuerySyntaxError 原样向上传递（供后续 Agent 自纠错）。

本模块 **禁止** 调用 LLM；Pipeline 拼接必须是纯函数、可单测。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from log_analysis.domain.errors import QuerySyntaxError
from log_analysis.domain.models import LogEvent, LogQuery
from log_analysis.ports.outbound.log_repository import LogRepository

if TYPE_CHECKING:
    pass

# 与 Phase 1 Schema 文档对齐的 fields 列表，便于 Insights 自动展开 @message JSON
_DEFAULT_FIELDS = "@timestamp, level, service, request_id, message, error_code"

# CloudWatch Insights `like /.../` 中需要转义的正则元字符
_REGEX_SPECIAL_CHARS = re.compile(r"([\\.^$|?*+(){}\[\]])")


class LogQueryService:
    """
    结构化日志查询应用服务。

    典型用法：
        repo = CloudWatchLogRepository()
        service = LogQueryService(repo)
        events = service.query(LogQuery(...))
    """

    def __init__(self, repo: LogRepository) -> None:
        # 依赖注入出站端口，便于单测 mock、后续切换 Chroma 等实现
        self._repo = repo

    def query(self, query: LogQuery) -> list[LogEvent]:
        """
        执行结构化日志查询。

        流程：
            build_pipeline(query) → 写入 raw_pipeline → repo.query_logs

        异常：
            QuerySyntaxError / LogBackendError 由 Repository 抛出，本方法不包装、不吞掉。
        """
        pipeline = self.build_pipeline(query)
        # model_copy 避免修改调用方传入的 query 对象
        query_for_repo = query.model_copy(update={"raw_pipeline": pipeline})
        return self._repo.query_logs(query_for_repo)

    def build_pipeline(self, query: LogQuery) -> str:
        """
        Based on LogQuery object, build CloudWatch Logs Insights Pipeline statements

        语义约定（与 Phase 2 文档一致）：
            - raw_pipeline is not null: directly return；
            - otherwise：concat fields / filter / sort / limit；
            - start_time / end_time / log_group 不进 Pipeline，由 Repository 传给 StartQuery API。
        """

        # ---- if pipeline statement is given(by agent or user): directly return raw pipeline----
        explicit = (query.raw_pipeline or "").strip()
        if explicit:
            return explicit

        # ---- no raw pipeline given: concat to build pipeline ----
        lines: list[str] = [f"fields {_DEFAULT_FIELDS}"]

        # filter: level / service / request_id
        equality_parts: list[str] = []
        if query.level is not None and str(query.level).strip():
            equality_parts.append(
                f'level = "{_escape_insights_string(query.level)}"'
            )
        if query.service is not None and str(query.service).strip():
            equality_parts.append(
                f'service = "{_escape_insights_string(query.service)}"'
            )
        if query.request_id is not None and str(query.request_id).strip():
            equality_parts.append(
                f'request_id = "{_escape_insights_string(query.request_id)}"'
            )

        # if there is any filtered fields, concat with "and"
        if equality_parts:
            lines.append("| filter " + " and ".join(equality_parts))

        # keyword：for message, do regular expression match
        if query.keyword is not None and str(query.keyword).strip():
            pattern = _escape_regex_pattern(query.keyword)
            lines.append(f"| filter message like /{pattern}/")

        # 时间倒序 + 条数上限（limit 默认 20，定义在 LogQuery 模型上）
        lines.append("| sort @timestamp desc")
        lines.append(f"| limit {query.limit}")

        return "\n".join(lines)


def _escape_insights_string(value: str) -> str:
    """
    转义 Insights 双引号字符串字面量中的 \\ 与 \"。

    例：Order"Svc → Order\\"Svc
    """
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


def _escape_regex_pattern(value: str) -> str:
    """
    转义 keyword，使其作为 CloudWatch `like /.../` 中的字面量子串匹配。

    策略：对正则元字符加反斜杠，避免用户输入 . * 等被当成通配符；
    斜杠 / 也需转义，否则会提前结束正则定界符。
    """
    text = str(value)
    # 先转义反斜杠，再转义其它元字符与定界符 /
    escaped = text.replace("\\", "\\\\")
    escaped = _REGEX_SPECIAL_CHARS.sub(r"\\\1", escaped)
    escaped = escaped.replace("/", r"\/")
    return escaped
