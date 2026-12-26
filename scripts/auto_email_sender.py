#!/usr/bin/env python3
"""aikorea24 이메일 자동 발송기 — 브리핑 기사 + AI 도구 추천"""

import json
import os
import re
import socket
import subprocess
import sys
from datetime import datetime
from pathlib import Path

# Brevo 인증 IP 화이트리스트에는 공인 IPv4(58.11.95.17)만 등록돼 있다.
# requests는 IPv6 주소(2001:fb1::)로 먼저 접속하면 전부 401로 실패하므로 IPv4로 고정한다.
_gai = socket.getaddrinfo


def _ipv4_only(host, port, *a, **kw):
    hits = [r for r in _gai(host, port, 0, socket.SOCK_STREAM) if r[0] == socket.AF_INET]
    return hits or _gai(host, port, *a, **kw)


socket.getaddrinfo = _ipv4_only


def load_env():
    """~/.env.common에서 환경변수 로드"""
    env_path = os.path.expanduser("~/.env.common")
    if os.path.exists(env_path):
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip())

    project_env = Path(__file__).resolve().parent.parent / ".env"
    if project_env.exists():
        with open(project_env) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ[k.strip()] = v.strip()


def _d1_query(sql: str) -> list[dict]:
    """wrangler d1 execute JSON 출력에서 results 배열 추출"""
    load_env()  # 셸 주입 토큰(옛 계정) 대신 프로젝트 .env 토큰을 쓰지 않으면 7403으로 전부 실패
    root = Path(__file__).resolve().parent.parent
    env = dict(os.environ)
    try:
        r = subprocess.run(
            ["/opt/homebrew/bin/wrangler", "d1", "execute", "aikorea24-db", "--remote", "--command", sql],
            capture_output=True, text=True, timeout=60, cwd=str(root), env=env,
        )
        if r.returncode != 0:
            return []
        m = re.search(r'"results"\s*:\s*(\[[\s\S]*?\])\s*,\s*"success"', r.stdout)
        if m:
            return json.loads(m.group(1))
    except Exception:
        pass
    return []


def get_today_briefing():
    """D1에서 오늘 브리핑 조회 (최신 시퀀스)"""
    today = datetime.now().strftime("%Y-%m-%d")
    rows = _d1_query(
        f"SELECT b.id, b.date, b.intro, b.status, "
        f"GROUP_CONCAT(bi.news_id) as news_ids "
        f"FROM briefings b "
        f"LEFT JOIN briefing_items bi ON b.id = bi.briefing_id "
        f"WHERE b.date LIKE '{today}%' AND b.status = 'published' "
        f"GROUP BY b.id ORDER BY b.date DESC LIMIT 1"
    )
    return rows[0] if rows else None


def get_briefing_items(briefing_id):
    """브리핑 아이템 조회"""
    return _d1_query(
        # AIK24-PIPE-07: "원문 읽기"는 제공사 모델 페이지(origin_link)를 우선한다.
        # 비무료 뉴스는 origin_link 가 NULL 이라 link(실제 원문)가 그대로 쓰인다.
        f"SELECT bi.*, n.title as news_title, n.description as news_desc, "
        f"COALESCE(n.origin_link, n.link) as news_link, n.source as news_source "
        f"FROM briefing_items bi "
        f"LEFT JOIN news n ON bi.news_id = n.id "
        f"WHERE bi.briefing_id = {briefing_id} "
        f"ORDER BY bi.sort_order ASC"
    )


# AIK24-EMAIL-03: 뉴스레터 "오늘의 신규 AI 도구" 중복 발송 방지 —
# 한 번 실어 보낸 도구(slug)를 기록하고 다음 호부터 제외한다.
# D1 의 updated_at 최신순만 보기 때문에 도구 데이터가 그대로면 같은 6건이 매일 반복되던 문제
# (2026-12-23~26 4회 연속 동일 6종). 상태 파일은 scripts/logs/ 규칙을 따르며
# 발송 성공(HTTP 200/201) 후에만 갱신한다.
# 시드 94종 = 2026-10-12~12-26 뉴스레터 68호 '오늘의 신규 AI 도구' 섹션에 실제로 실린
# 도구 중 현재 md 에 남아 있는 slug 전부(12-23~26 4회 발송 6종 포함). 6종만 시드하면
# 다음 호에 12-16~21 발송분(RenderLion·원더브릭스·NOVIARO 등)이 또 나가므로 전체 이력으로 채웠다.
STATE_PATH = Path(__file__).resolve().parent / "logs" / "newsletter_tools_sent.json"


def _tool_key(tool):
    """발송 이력 키 — 도구 상세 URL(/tools/<slug>/)의 기준이자 md·제출본 양쪽에서
    중복이 없는 식별자인 slug 를 쓴다 (submit.ts 가 md/D1 과 겹치면 -2 를 붙여 발급).
    slug 가 비어 있는 레거시 행만 소문자·공백 정규화한 name 으로 대체한다."""
    slug = str(tool.get("slug") or "").strip().lower()
    if slug:
        return slug
    return re.sub(r"\s+", " ", str(tool.get("name") or "").strip().lower())


def _load_sent(state_path=None):
    """발송 완료 도구 키 집합. 파일이 없거나 깨져 있으면 빈 집합으로 보고
    (발송을 막지 않는다) 경고만 남긴다."""
    path = Path(state_path) if state_path else STATE_PATH
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {str(k).strip().lower() for k, v in data.items() if v and str(k).strip()}
        print(f"  ⚠ 발송 기록 형식 이상({path.name}) — 빈 기록으로 진행")
    except FileNotFoundError:
        pass
    except Exception as e:
        print(f"  ⚠ 발송 기록 읽기 실패({path.name}): {e} — 빈 기록으로 진행")
    return set()


def _mark_sent(slugs, state_path=None):
    """발송 성공한 도구 키를 상태 파일에 추가 저장한다 (UTF-8, 원자적 교체)."""
    keys = {str(s).strip().lower() for s in slugs if s and str(s).strip()}
    if not keys:
        return
    path = Path(state_path) if state_path else STATE_PATH
    sent = _load_sent(path) | keys
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({k: True for k in sorted(sent)}, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def get_tools():
    """D1에서 AI 도구 목록 조회 (최신 6개) — md 동기화본(tools) + 사용자 등록본(tool_submissions published) 합산.
    같은 이름이 양쪽에 있으면 사용자 등록본을 우선한다 (AIK24-EMAIL-02).
    이미 뉴스레터로 발송한 도구(slug)는 제외한다 (AIK24-EMAIL-03)."""
    rows = _d1_query(
        "SELECT name, slug, tagline, category, price, korean_support, difficulty, updated_at, prio FROM ("
        "SELECT name, slug, tagline, category, price, korean_support, difficulty, updated_at, 1 AS prio "
        "FROM tools "
        "UNION ALL "
        "SELECT name, slug, description AS tagline, category, "
        "COALESCE(NULLIF(price_detail, ''), price_model) AS price, korean_support, "
        "COALESCE(difficulty, '보통') AS difficulty, updated_at, 2 AS prio "
        "FROM tool_submissions WHERE status = 'published'"
        ") ORDER BY updated_at DESC"
    )
    # EMAIL-02 §4-2: 같은 name 이 양쪽에 있으면 사용자 등록본(prio 2) 을 남기고 1건만 쓴다.
    best = {}
    for r in rows:
        cur = best.get(r["name"])
        if cur is None or r["prio"] > cur["prio"]:
            best[r["name"]] = r
    sent = _load_sent()
    fresh = [r for r in best.values() if _tool_key(r) not in sent]
    ranked = sorted(fresh, key=lambda r: r.get("updated_at") or "", reverse=True)
    return [
        {k: v for k, v in r.items() if k != "prio"} for r in ranked[:6]
    ]


def esc(s):
    if not s:
        return ""
    return (str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;"))


# ---- 표시 정리 (AIK24-PIPE-04 §작업2) -------------------------------------
# briefing_items.comment 에는 LLM 설명 문장과 함께 개발자용 부가정보가 저장된다:
# 12문항 평가 verdict / (a)·(b) CLI 접근성 문구 / "설정: {...}" JSON /
# blog_draft_generator 가 덧붙이는 "👉 자세한 분석: https://..." 텍스트 링크.
# 이메일에는 설명 문장만 남긴다. 규칙은 src/lib/briefing-comment.ts 의
# cleanBriefingComment() 와 동일하다 — 한쪽만 고치면 웹과 메일 표시가 어긋난다.
_COMMENT_DROP_RE = re.compile(
    r"^\s*(?:"
    r"12문항 평가|OpenCode 동작 확인됨|현재 추천 Top 3 대비|"
    r"\(a\) OpenCode 모델 선택기|\(b\) 커스텀 프로바이더 설정 후 연결|"
    r"프로바이더:|설정:\s*\{|👉 자세한 분석:|"
    r"OpenCode에서 무료로 사용 가능|로컬 브리지|"
    r"모델:\s*https?://|사용법:\s*Ollama"
    r")"
)


def clean_comment_for_display(comment):
    """이메일 본문에 표시할 설명 문장만 남긴다 (AIK24-PIPE-04 §작업2)."""
    if not comment:
        return ""
    kept = [line for line in str(comment).split("\n")
            if not _COMMENT_DROP_RE.match(line)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def generate_email_html(briefing, items, tools=None):
    """이메일 HTML 생성 — 브리핑 기사 + AI 도구 추천
    tools 를 넘기면 그 목록을 그대로 쓰고, None 이면 get_tools() 로 조회한다."""
    today = datetime.now().strftime("%Y-%m-%d")
    date = briefing.get("date", "")
    intro = briefing.get("intro", "")

    # TOC
    toc_html = ""
    if items:
        toc_html = f"""
        <tr>
          <td style="padding:16px 24px;background:#eff6ff;">
            <table width="100%" cellpadding="0" cellspacing="0">
              <tr>
                <td style="font-size:13px;font-weight:700;color:#1e40af;padding-bottom:8px;">
                  📋 오늘의 브리핑
                </td>
              </tr>
              {''.join(f'''
              <tr>
                <td style="font-size:13px;color:#1f2937;line-height:1.8;">
                  {i + 1}. {esc(item.get("news_title", ""))}
                </td>
              </tr>''' for i, item in enumerate(items))}
            </table>
          </td>
        </tr>"""
    # Items (v2: 상위 4개만 상세 표시 — AIK24-PIPE-02 Step 4, 선택지 (b) 스코어 상위 N개만 발송)
    display_items = items[:4] if len(items) > 4 else items
    total_count = len(items)

    items_html = ""
    for item in display_items:
        sort_order = item.get("sort_order") or ""
        title = item.get("news_title", "")
        # AIK24-PIPE-04 §작업2: verdict·(a)/(b)·설정 JSON·'자세한 분석' 텍스트 링크를 숨긴다.
        comment = clean_comment_for_display(item.get("comment", ""))
        # AIK24-PIPE-04 §작업2: 회색 메타데이터 줄(news_desc)은 표시하지 않는다.
        # 무료 LLM 행에서는 'Beam Free — CLI에서 입출력 모두 무료. 컨텍스트 1,048,576 토큰.
        # OpenCode 설정: {...} 프로바이더 갱신일 2026-10-16.' 같은 기계 메타데이터가
        # 코멘트 박스 아래 그대로 노출됐다.
        briefing_url = f"https://aikorea24.kr/briefing/{date}{'#item-' + str(sort_order) if sort_order else ''}"

        items_html += f"""
        <tr>
          <td style="padding:16px 0;border-bottom:1px solid #e5e7eb;">
            <table width="100%" cellpadding="0" cellspacing="0">
              <tr>
                <td style="padding-bottom:8px;">
                  <span style="display:inline-block;width:20px;height:20px;background:#2563eb;color:#fff;border-radius:50%;font-size:11px;text-align:center;line-height:20px;margin-right:6px;vertical-align:middle;">{sort_order}</span>
                  <span style="font-size:15px;color:#111827;font-weight:700;vertical-align:middle;">{esc(title)}</span>
                </td>
              </tr>
              {f'<tr><td style="background:#f0f9ff;border-left:4px solid #3b82f6;padding:8px 12px;font-size:13px;color:#1e40af;line-height:1.5;margin-top:4px;">{esc(comment)}</td></tr>' if comment else ''}
              <tr><td style="padding-top:8px;">
                <a href="{briefing_url}" style="font-size:12px;color:#2563eb;text-decoration:underline;font-weight:600;">
                  AI코리아24에서 자세히 보기 →
                </a>
              </td></tr>
            </table>
          </td>
        </tr>"""

    if total_count > 3:
        items_html += f"""
        <tr>
          <td style="padding:16px 0;text-align:center;">
            <a href="https://aikorea24.kr/briefing/{date}"
               style="display:inline-block;padding:10px 24px;background:#2563eb;color:#ffffff;border-radius:8px;font-size:14px;font-weight:600;text-decoration:none;">
              👉 오늘의 브리핑 {total_count}개 전체 보기 →
            </a>
          </td>
        </tr>"""

    # Tools
    if tools is None:
        tools = get_tools()
    tools_html = ""
    if tools:
        tool_rows = []
        for t in tools:
            name = esc(t.get("name", ""))
            slug = t.get("slug", "")
            tagline = esc(t.get("tagline", ""))
            category = esc(t.get("category", ""))
            price = esc(t.get("price", ""))
            difficulty = esc(t.get("difficulty", ""))
            kr_flag = "🇰🇷 " if t.get("korean_support") else ""
            price_color = "#059669" if price and ("무료" in price or "Free" in price) else "#6b7280"

            cat_tag = f'<span style="display:inline-block;background:#f3f4f6;color:#374151;font-size:11px;padding:2px 8px;border-radius:12px;margin-right:4px;">{category}</span>' if category else ""
            diff_line = f'<tr><td colspan="2" style="font-size:12px;color:#9ca3af;padding-top:2px;line-height:1.4;">⭐ 난이도: {difficulty}</td></tr>' if difficulty else ""

            tool_rows.append(f"""
              <tr>
                <td style="padding:8px 0;border-bottom:1px solid #f3f4f6;">
                  <table width="100%" cellpadding="0" cellspacing="0">
                    <tr>
                      <td style="font-size:14px;font-weight:600;color:#111827;">
                        {kr_flag}{name}
                      </td>
                      <td style="text-align:right;font-size:11px;">
                        {cat_tag}
                        <span style="color:{price_color};">{price}</span>
                      </td>
                    </tr>
                    <tr>
                      <td colspan="2" style="font-size:13px;color:#6b7280;padding-top:4px;line-height:1.4;">
                        {tagline}
                      </td>
                    </tr>
                    {diff_line}
                    <tr>
                      <td colspan="2" style="padding-top:6px;">
                        <a href="https://aikorea24.kr/tools/{slug}/"
                           style="font-size:12px;color:#2563eb;text-decoration:underline;">
                          AI코리아24에서 자세히 보기 →
                        </a>
                      </td>
                    </tr>
                  </table>
                </td>
              </tr>""")

        tools_html = f"""
        <tr>
          <td style="padding:24px 0 8px 0;">
            <table width="100%" cellpadding="0" cellspacing="0" style="border-top:2px solid #e5e7eb;padding-top:24px;">
              <tr>
                <td style="font-size:16px;font-weight:700;color:#1f2937;padding-bottom:16px;">
                  🛠️ 오늘의 신규 AI 도구
                </td>
              </tr>
              {''.join(tool_rows)}
              <tr>
                <td style="padding:12px 0;text-align:center;">
                  <a href="https://aikorea24.kr/tools/"
                     style="font-size:13px;color:#2563eb;text-decoration:underline;">
                    🔎 모든 AI 도구 보기 →
                  </a>
                </td>
              </tr>
            </table>
          </td>
        </tr>"""

    html = f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body style="margin:0;padding:0;background:#f9fafb;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="max-width:600px;margin:0 auto;">
    <tr>
      <td style="padding:32px 24px 16px 24px;background:#1e3a5f;text-align:center;">
        <div style="margin-bottom:8px;"><img src="https://aikorea24.kr/mascot-tiger.png" alt="AI코리아24 마스코트" style="width:80px;height:80px;" /></div>
        <h1 style="color:#fff;font-size:26px;margin:0;letter-spacing:2px;">AI코리아24</h1>
        <p style="color:#94a3b8;font-size:13px;margin:4px 0 0 0;">오늘의 AI 브리핑 — {date}</p>
      </td>
    </tr>
    <tr>
      <td style="height:3px;background:linear-gradient(90deg,#3b82f6,#8b5cf6);padding:0;font-size:1px;line-height:3px;">&nbsp;</td>
    </tr>
    {toc_html}
    {f'''
    <tr>
      <td style="padding:20px 24px;background:#fff;border-bottom:1px solid #e5e7eb;">
        <p style="font-size:14px;color:#374151;line-height:1.6;margin:0;">{esc(intro)}</p>
      </td>
    </tr>''' if intro else ''}
    <tr>
      <td style="padding:0 24px;background:#fff;">
        <table width="100%" cellpadding="0" cellspacing="0">
          {items_html}
          <tr>
            <td style="padding:20px 24px;background:#fff;border-bottom:1px solid #e5e7eb;">
              <p style="font-size:14px;color:#374151;line-height:1.6;margin:0;"><a href="https://emdash.aikorea24.kr/posts/free-models" style="color:#2563eb;text-decoration:none;">💡 무료로 쓸 수 있는 AI 모델 목록 보기 →</a></p>
            </td>
          </tr>
          {tools_html}
        </table>
      </td>
    </tr>
    <tr>
      <td style="padding:24px;text-align:center;color:#9ca3af;font-size:12px;">
        <p style="margin:0;">AI코리아24 · 매일 아침 AI 소식을 전해드립니다</p>
        <p style="margin:4px 0 0 0;">
          <a href="https://aikorea24.kr/unsubscribe/" style="color:#9ca3af;text-decoration:underline;">구독 해지</a>
        </p>
      </td>
    </tr>
  </table>
</body>
</html>"""
    return html


def get_subscribers_from_brevo(list_id=2):
    """Brevo GET /v3/contacts로 구독자 이메일 목록 조회"""
    load_env()

    api_key = os.environ.get("BREVO_API_KEY")
    if not api_key:
        print("❌ BREVO_API_KEY not set")
        return []

    import requests

    url = "https://api.brevo.com/v3/contacts"
    headers = {"api-key": api_key}
    params = {"listIds": list_id, "limit": 500}

    try:
        resp = requests.get(url, headers=headers, params=params)
        if resp.status_code != 200:
            print(f"❌ Brevo contacts 조회 실패 ({resp.status_code})")
            return []
        contacts = resp.json().get("contacts", [])
        emails = []
        for c in contacts:
            email = c.get("email")
            if email:
                emails.append(email)
        return emails
    except Exception as e:
        print(f"❌ Brevo contacts 조회 예외: {e}")
        return []


def _is_test_email(email):
    """sample/test/verify-test/example 패턴 필터링"""
    return (
        email.startswith("sample@")
        or email.startswith("test-")
        or email.startswith("verify-test@")
        or "@example." in email
    )


def send_email_via_brevo(briefing, items):
    """Brevo API로 이메일 발송"""
    load_env()

    api_key = os.environ.get("BREVO_API_KEY")
    if not api_key:
        print("❌ BREVO_API_KEY not set")
        return False

    # 발송할 도구 목록은 미리 뽑아 둔다 — 발송 성공 후 이 목록만 발송 기록에 남긴다.
    tools = get_tools()
    html = generate_email_html(briefing, items, tools)

    import requests

    url = "https://api.brevo.com/v3/smtp/email"
    headers = {
        "api-key": api_key,
        "Content-Type": "application/json"
    }

    # Brevo에서 구독자 목록 조회
    subscribers = get_subscribers_from_brevo(list_id=2)
    if subscribers:
        print(f"  → Brevo 구독자 {len(subscribers)}명 조회")

    # sample/test/example 이메일 필터링
    emails = [e for e in subscribers if not _is_test_email(e)]
    if len(emails) < len(subscribers):
        print(f"  → 테스트 이메일 {len(subscribers) - len(emails)}건 필터링")

    # 폴백: SUBSCRIBER_EMAIL
    if not emails:
        fallback = os.environ.get("SUBSCRIBER_EMAIL", "")
        if fallback:
            print(f"  → 구독자 목록 없음, SUBSCRIBER_EMAIL 폴백: {fallback}")
            emails = [fallback]

    if not emails:
        print("❌ 발송할 이메일 없음 (Brevo 실패 + SUBSCRIBER_EMAIL 빈값)")
        return False

    payload = {
        "sender": {"name": "AI코리아24", "email": "info@aikorea24.kr"},
        "subject": f"AI코리아24 뉴스레터 - {briefing.get('date', '')}",
        "htmlContent": html,
        "to": [{"email": e} for e in emails]
    }

    print(f"  → 개별 발송: {len(emails)}명")

    resp = requests.post(url, json=payload, headers=headers)

    if resp.status_code not in [200, 201]:
        print(f"❌ API 오류 ({resp.status_code}): {resp.text}")
        return False

    print(f"  ✅ 발송 성공 (HTTP {resp.status_code})")
    try:
        _mark_sent([_tool_key(t) for t in tools])
    except Exception as e:
        print(f"  ⚠ 발송 기록 저장 실패: {e} — 다음 호에 같은 도구가 다시 나올 수 있음")
    if resp.status_code == 201:
        try:
            msg_id = resp.json().get("messageId", "")
            print(f"  📧 Message ID: {msg_id}")
        except Exception:
            pass
    return True


def main():
    import cfnew
    cfnew.check_quota(threshold=0.8)  # [D1-GUARD] 읽기 한도 80% 초과 시 중단
    print("=== aikorea24 이메일 자동 발송 ===\n")

    print("[1/3] 오늘 브리핑 조회...")
    briefing = get_today_briefing()
    if not briefing:
        print("  오늘 발행된 브리핑 없음")
        return

    print(f"  브리핑 날짜: {briefing.get('date')}")
    print(f"  상태: {briefing.get('status')}\n")

    print("[2/3] 브리핑 아이템 조회...")
    items = get_briefing_items(briefing["id"])
    print(f"  아이템 수: {len(items)}건\n")
    print("  도구 목록 조회 병행...")

    print("[3/3] 이메일 발송...")
    success = send_email_via_brevo(briefing, items)

    if success:
        print("\n=== 이메일 발송 완료 ===")
    else:
        print("\n=== 이메일 발송 실패 ===")
        raise RuntimeError("이메일 발송 실패 (Brevo API 오류)")


if __name__ == "__main__":
    main()
