"""
LogQueryService 单元测试（mock LogRepository，不调用 AWS）。
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from log_analysis.adapters.outbound.cloudwatch_log_repository import CloudWatchLogRepository
from log_analysis.domain.errors import QuerySyntaxError
from log_analysis.domain.models import LogEvent, LogQuery
from log_analysis.ports.outbound.log_repository import LogRepository
from log_analysis.services.log_query_service import LogQueryService



def _base_query(**overrides) -> LogQuery:
    """构造带默认时间范围的 LogQuery，减少各用例重复代码。"""
    defaults = {
        "log_group": "/apps/light-log-analyzer/dev",
        "start_time": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "end_time": datetime(2026, 1, 2, tzinfo=timezone.utc),
    }
    defaults.update(overrides)
    return LogQuery(**defaults)


# ------------------------------------------------------------------
# build_pipeline — 纯函数拼接
# ------------------------------------------------------------------


def test_build_pipeline_only_limit_uses_default_fields_and_limit():
    repo = CloudWatchLogRepository()
    service = LogQueryService(repo)
    pipeline = service.build_pipeline(_base_query(limit=20))

    assert "fields @timestamp, level, service, request_id, message, error_code" in pipeline
    assert "| filter" not in pipeline
    assert "| sort @timestamp desc" in pipeline
    assert pipeline.endswith("| limit 20")


def test_build_pipeline_level_and_service_combined_in_one_filter():
    repo = CloudWatchLogRepository()
    service = LogQueryService(repo)
    pipeline = service.build_pipeline(
        _base_query(level="ERROR", service="OrderService", limit=10)
    )

    assert 'level = "ERROR"' in pipeline
    assert 'service = "OrderService"' in pipeline
    assert " and " in pipeline
    # level 与 service 应在同一 filter 行
    filter_lines = [ln for ln in pipeline.splitlines() if ln.startswith("| filter")]
    assert len(filter_lines) == 1
    assert "level" in filter_lines[0] and "service" in filter_lines[0]


def test_build_pipeline_keyword_uses_like_with_escaped_special_chars():
    # 点号在正则中是通配符，转义后应匹配字面量 "a.b"
    repo = CloudWatchLogRepository()
    service = LogQueryService(repo)
    pipeline = service.build_pipeline(_base_query(keyword="a.b", limit=5))

    assert "| filter message like /a\\.b/" in pipeline


def test_build_pipeline_request_id_equality_filter():
    repo = CloudWatchLogRepository()
    service = LogQueryService(repo)
    pipeline = service.build_pipeline(_base_query(request_id="req-123", limit=5))

    assert 'request_id = "req-123"' in pipeline


def test_build_pipeline_raw_pipeline_takes_priority_over_structured_fields():
    custom = 'fields @message | limit 3'
    repo = CloudWatchLogRepository()
    service = LogQueryService(repo)
    pipeline = service.build_pipeline(
        _base_query(
            raw_pipeline=custom,
            level="ERROR",
            service="OrderService",
            keyword="Timeout",
            request_id="req-999",
            limit=99,
        )
    )

    assert pipeline == custom
    assert "ERROR" not in pipeline
    assert "OrderService" not in pipeline


def test_build_pipeline_escapes_quotes_in_string_filters():
    repo = CloudWatchLogRepository()
    service = LogQueryService(repo)
    pipeline = service.build_pipeline(
        _base_query(service='Order"Svc', level="ERROR", limit=5)
    )

    assert 'service = "Order\\"Svc"' in pipeline


# ------------------------------------------------------------------
# LogQueryService.query — 与 Repository 协作
# ------------------------------------------------------------------


def test_query_passes_built_pipeline_to_repo_and_returns_events():
    repo = MagicMock()
    event = LogEvent(level="INFO", message="ok")
    repo.query_logs.return_value = [event]

    service = LogQueryService(repo)
    q = _base_query(level="WARN", limit=7)
    result = service.query(q)

    assert result == [event]
    repo.query_logs.assert_called_once()
    passed_query: LogQuery = repo.query_logs.call_args[0][0]
    assert passed_query.raw_pipeline is not None
    assert 'level = "WARN"' in passed_query.raw_pipeline
    assert passed_query.limit == 7
    # 调用方原始 query 不应被就地修改
    assert q.raw_pipeline is None


def test_query_with_raw_pipeline_passes_through_unchanged():
    repo = MagicMock()
    repo.query_logs.return_value = []

    service = LogQueryService(repo)
    raw = "fields @message | limit 1"
    service.query(_base_query(raw_pipeline=raw, level="ERROR"))

    passed_query: LogQuery = repo.query_logs.call_args[0][0]
    assert passed_query.raw_pipeline == raw


def test_query_propagates_query_syntax_error_without_wrapping():
    repo = MagicMock()
    original = QuerySyntaxError(
        message="MalformedQueryException: bad syntax",
        query='fields @timestamp | badop',
    )
    repo.query_logs.side_effect = original

    service = LogQueryService(repo)

    with pytest.raises(QuerySyntaxError) as exc_info:
        service.query(_base_query(level="ERROR"))

    # 必须是同一异常对象或至少保留 message / query 原文
    assert exc_info.value is original
    assert "MalformedQueryException" in str(exc_info.value)
    assert exc_info.value.query == 'fields @timestamp | badop'


def query_CW():
    repo = CloudWatchLogRepository()
    service = LogQueryService(repo)

    log_query = LogQuery()
    log_events_list = service.query(log_query)

    print(log_events_list)
