"""tests/test_newsletter_tools_dedup.py

AIK24-EMAIL-03 — 뉴스레터 "오늘의 신규 AI 도구" 중복 발송 방지.

2026-12-23~26 4회 연속 같은 6종이 실렸고, 그 이전 호(12-15~21)에도 이미 보낸 도구가
반복됐다. auto_email_sender.get_tools() 가 D1 updated_at 최신순 상위 6건만 뽑았고
발송 이력이 없었기 때문이다. 여기서는 D1(_d1_query)·Brevo(requests.post) 를 mock 하고
임시 디렉터리의 STATE_PATH 로 필터·기록·HTML 섹션 생략을 검증한다(네트워크·실발송 없음).

실행: python3 -m pytest tests/test_newsletter_tools_dedup.py -q
"""
import json
import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import auto_email_sender as aes  # noqa: E402

# 2026-12-23~26 4회 연속 발송된 6종 (시드에 반드시 있어야 하는 최소 집합)
LAST_SIX_SLUGS = ["livegen", "sprites", "kogashitsuka-ai", "roamovie", "heungul", "hproxy-mcp"]
# 12-15~21 발송분 — 6종만 시드하면 다음 호에 또 나가는 도구들
EARLIER_DEC_SLUGS = ["renderlion", "wonder-bricks", "noviaro", "ai-fundosai", "crm", "guruowl"]

BRIEFING = {"id": 1, "date": "2026-12-26", "intro": "오늘의 AI 소식입니다."}
ITEMS = [
    {"sort_order": 1, "news_title": "테스트 기사", "comment": "설명 문장", "news_link": "https://aikorea24.kr/x"},
]


def row(name, slug, updated_at, prio=2):
    """D1 tools / tool_submissions UNION 행 모양."""
    return {
        "name": name, "slug": slug, "tagline": f"{name} 설명", "category": "기타",
        "price": "무료", "korean_support": 0, "difficulty": "중급",
        "updated_at": updated_at, "prio": prio,
    }


# 시드에 이미 기록된(과거 뉴스레터로 나간) 도구
SENT_ROWS = [
    row("LiveGen", "livegen", "2026-12-21", 2),
    row("Sprites", "sprites", "2026-12-21", 2),
    row("Kogashitsuka AI", "kogashitsuka-ai", "2026-12-21", 2),
    row("Roamovie", "roamovie", "2026-12-19", 2),
    row("흥얼 (Heungul)", "heungul", "2026-12-18", 2),
    row("HProxy MCP", "hproxy-mcp", "2026-12-15", 2),
    row("RenderLion", "renderlion", "2026-12-15", 2),
    row("원더브릭스 (Wonder Bricks)", "wonder-bricks", "2026-12-15", 2),
    row("NOVIARO (노비아로)", "noviaro", "2026-12-11", 2),
]
# 시드에 없어서 아직 한 번도 뉴스레터로 나가지 않은 도구
NEVER_SENT_ROWS = [
    row("Morse", "morse", "2026-11-30", 2),
    row("APIMODELS", "apimodels", "2026-11-26", 2),
    row("Kling AI", "kling", "2026-11-25", 2),
]


@pytest.fixture
def state(tmp_path, monkeypatch):
    """저장소 시드 파일 내용을 임시 STATE_PATH 로 복사하고 aes.STATE_PATH 를 갈아끼운다."""
    repo_seed_path = aes.STATE_PATH
    seed = json.loads(repo_seed_path.read_text(encoding="utf-8"))
    path = tmp_path / "logs" / "newsletter_tools_sent.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(seed), encoding="utf-8")
    monkeypatch.setattr(aes, "STATE_PATH", path)
    return {"path": path, "seed": seed, "repo_seed_path": repo_seed_path}


def _written(state):
    return json.loads(state["path"].read_text(encoding="utf-8"))


def _arm_brevo(monkeypatch, status_code):
    """Brevo 발송 경로를 mock 한다. 반환값은 requests.post 에 넘어간 mock 응답."""
    resp = mock.Mock()
    resp.status_code = status_code
    resp.text = "error" if status_code not in (200, 201) else ""
    resp.json.return_value = {"messageId": "test-message-id"}
    monkeypatch.setattr(aes, "load_env", lambda: None)
    monkeypatch.setenv("BREVO_API_KEY", "test-key")
    monkeypatch.setattr(aes, "get_subscribers_from_brevo", lambda list_id=2: ["reader@aikorea24.kr"])
    monkeypatch.setattr(aes, "_d1_query", lambda sql: list(SENT_ROWS + NEVER_SENT_ROWS))
    monkeypatch.setattr("requests.post", lambda *a, **kw: resp)
    return resp


# ── 상태 파일 ───────────────────────────────────────────────────────────────

def test_repo_seed_contains_recent_sent_tools(state):
    """추적되는 시드 파일에 12-23~26 발송 6종·12월 이전 발송분이 들어 있다."""
    sent = aes._load_sent(state["repo_seed_path"])
    for slug in LAST_SIX_SLUGS + EARLIER_DEC_SLUGS:
        assert slug in sent
    # 2026-10-12~12-26 68호 이력 전체(현재 md 에 남은 94종)가 시드
    assert len(sent) >= 90


def test_missing_state_file_is_empty(tmp_path):
    assert aes._load_sent(tmp_path / "nope.json") == set()


def test_corrupt_state_file_is_empty_without_raising(tmp_path):
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert aes._load_sent(broken) == set()


def test_mark_sent_creates_parent_dir_and_keeps_previous_keys(tmp_path):
    fresh = tmp_path / "new" / "sub" / "sent.json"
    aes._mark_sent(["Brand-New"], state_path=fresh)
    aes._mark_sent(["second-one"], state_path=fresh)
    assert json.loads(fresh.read_text(encoding="utf-8")) == {"brand-new": True, "second-one": True}


# ── get_tools 필터 ─────────────────────────────────────────────────────────

def test_seed_state_excludes_already_sent_tools(state, monkeypatch):
    """① 시드 상태에서 이미 보낸 도구는 제외되고 한 번도 안 보낸 도구만 온다."""
    monkeypatch.setattr(aes, "_d1_query", lambda sql: list(SENT_ROWS + NEVER_SENT_ROWS))
    tools = aes.get_tools()
    slugs = [t["slug"] for t in tools]
    assert slugs == ["morse", "apimodels", "kling"]
    assert not set(slugs) & set(state["seed"])


def test_new_tool_is_included_at_top(state, monkeypatch):
    """② 새 도구가 추가되면(updated_at 최신) 맨 위에 포함된다."""
    rows = SENT_ROWS + NEVER_SENT_ROWS + [row("New Arrival", "new-arrival", "2026-12-26", 2)]
    monkeypatch.setattr(aes, "_d1_query", lambda sql: rows)
    tools = aes.get_tools()
    assert tools[0]["slug"] == "new-arrival"
    assert len(tools) == 4  # 미발송 3종 + 신규 1종 (최대 6)
    assert not {t["slug"] for t in tools} & set(state["seed"])


def test_same_name_prefers_submission_slug_for_sent_key(state, monkeypatch):
    """같은 이름이 tools(prio 1)와 제출본(prio 2)에 있으면 제출본 slug 가 식별자."""
    rows = [
        row("Dupe Tool", "dupe-tool-old", "2026-12-10", 1),
        row("Dupe Tool", "dupe-tool-2", "2026-12-20", 2),
    ]
    aes._mark_sent(["dupe-tool-2"])
    monkeypatch.setattr(aes, "_d1_query", lambda sql: rows)
    assert aes.get_tools() == []


def test_legacy_row_without_slug_falls_back_to_name_key(state, monkeypatch):
    legacy = row("Legacy Tool", "", "2026-12-01", 1)
    legacy.pop("slug")
    assert aes._tool_key(legacy) == "legacy tool"
    aes._mark_sent(["legacy tool"])
    monkeypatch.setattr(aes, "_d1_query", lambda sql: [legacy])
    assert aes.get_tools() == []


# ── 발송 흐름 ───────────────────────────────────────────────────────────────

def test_send_failure_does_not_mark_sent(state, monkeypatch):
    """③ Brevo 발송 실패(500)면 상태 파일이 시드 그대로다."""
    before = _written(state)
    _arm_brevo(monkeypatch, 500)
    assert aes.send_email_via_brevo(BRIEFING, ITEMS) is False
    assert _written(state) == before
    assert not aes.STATE_PATH.with_name(aes.STATE_PATH.name + ".tmp").exists()


def test_send_success_marks_only_the_sent_tools(state, monkeypatch):
    """④ Brevo 발송 성공(201)이면 이번에 실린 도구만 기록에 추가된다."""
    _arm_brevo(monkeypatch, 201)
    assert aes.send_email_via_brevo(BRIEFING, ITEMS) is True
    written = _written(state)
    assert set(written) - set(state["seed"]) == {"morse", "apimodels", "kling"}
    for slug in LAST_SIX_SLUGS:
        assert written.get(slug) is True


def test_sent_tools_do_not_appear_in_next_email_html(state, monkeypatch):
    """④ 발송 성공 후에는 같은 도구가 다음 호 HTML 에 다시 나오지 않는다."""
    _arm_brevo(monkeypatch, 201)
    assert aes.send_email_via_brevo(BRIEFING, ITEMS) is True  # morse, apimodels, kling 기록
    html = aes.generate_email_html(BRIEFING, ITEMS)  # 다음 호 (tools=None → get_tools)
    assert "Morse" not in html
    assert "Kling AI" not in html
    assert "오늘의 신규 AI 도구" not in html  # 남은 미발송 0건 → 섹션 생략


def test_zero_tools_omits_new_tools_section():
    """⑤ 남은 도구가 0건이면 HTML 에서 '오늘의 신규 AI 도구' 섹션을 생략한다."""
    html = aes.generate_email_html(BRIEFING, ITEMS, tools=[])
    assert "오늘의 신규 AI 도구" not in html
    assert "모든 AI 도구 보기" not in html
    assert "테스트 기사" in html  # 브리핑 본문은 그대로


def test_tools_section_rendered_when_tools_exist():
    html = aes.generate_email_html(BRIEFING, ITEMS, tools=[row("New Arrival", "new-arrival", "2026-12-26")])
    assert "오늘의 신규 AI 도구" in html
    assert "New Arrival" in html
    assert "https://aikorea24.kr/tools/new-arrival/" in html
