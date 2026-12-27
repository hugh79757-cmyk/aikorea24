export const prerender = false;

import { env } from 'cloudflare:workers';
import type { APIRoute } from 'astro';
import { signSession } from '../../../../lib/auth';
import { sanitizeReturnTo } from '../../../../lib/redirect';

export const GET: APIRoute = async ({ request, redirect, cookies, locals }) => {
  const url = new URL(request.url);
  const code = url.searchParams.get('code');
  if (!code) return redirect('/?error=no_code');

  // OAuth state 파라미터 — 로그인 후 리다이렉트할 URL (Google이 그대로 반환)
  const state = url.searchParams.get('state') || '';

  const clientId = env.GOOGLE_CLIENT_ID || import.meta.env.GOOGLE_CLIENT_ID;
  const clientSecret = env.GOOGLE_CLIENT_SECRET || import.meta.env.GOOGLE_CLIENT_SECRET;

  const redirectUri = import.meta.env.PROD
    ? 'https://aikorea24.kr/api/auth/callback/google'
    : 'http://localhost:4321/api/auth/callback/google';

  const tokenRes = await fetch('https://oauth2.googleapis.com/token', {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({
      code, client_id: clientId, client_secret: clientSecret,
      redirect_uri: redirectUri, grant_type: 'authorization_code',
    }),
  });
  const tokenData = await tokenRes.json();
  if (!tokenData.access_token) {
    // 진단 로그(임시) — 원인 확정 후 제거. 예: invalid_client=시크릿 불일치, redirect_uri_mismatch, invalid_grant=code 재사용
    console.error('[auth:google] token_failed', tokenRes.status, JSON.stringify(tokenData), {
      hasClientId: !!clientId, hasSecret: !!clientSecret, redirectUri,
    });
    return redirect('/?error=token_failed');
  }

  const userRes = await fetch('https://www.googleapis.com/oauth2/v2/userinfo', {
    headers: { Authorization: `Bearer ${tokenData.access_token}` },
  });
  const user = await userRes.json();

  const db = env.DB;
  if (db) {
    // AIK24-AVATAR-01: 기존 회원 행은 INSERT OR IGNORE 로 건드리지 않는다.
    // 운영자가 users.avatar 를 NULL 로 지운 회원에게 Google 프로필 사진이
    // 다음 로그인에서 다시 저장되지 않도록, 이 INSERT 를 avatar 를 덮어쓰는
    // UPSERT/UPDATE 로 바꾸지 말 것.
    await db.prepare(
      `INSERT OR IGNORE INTO users (google_id, email, name, avatar) VALUES (?, ?, ?, ?)`
    ).bind(user.id, user.email, user.name, user.picture).run();

    const dbUser = await db.prepare(
      `SELECT id, name, email, avatar, role FROM users WHERE google_id = ?`
    ).bind(user.id).first();

    const sessionData = await signSession(dbUser, (locals as any).sessionSecret);
    cookies.set('session', sessionData, {
      path: '/', httpOnly: true, secure: import.meta.env.PROD, domain: import.meta.env.PROD ? '.aikorea24.kr' : undefined,
      sameSite: 'lax', maxAge: 60 * 60 * 24 * 7,
    });
    console.error('[auth:google] session cookie set, dbUser id=', dbUser?.id ?? 'none');
  }

  // 로그인 전에 sanitize 했고, Google을 경유하면서 state가 조작됐을 수 있으므로 한 번 더 검증.
  const safeState = sanitizeReturnTo(state);

  // 안전한 상대 경로 또는 허용된 절대 URL이면 그곳으로, 아니면 홈으로
  if (safeState) {
    return redirect(safeState);
  }
  return redirect('/');
};
