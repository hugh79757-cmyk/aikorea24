/**
 * AIK24-AVATAR-01 — 프로필 사진 삭제(비공개) 후 재표시 방지 계약 테스트
 * 실행: npm run test:js (node --test tests/js/*.test.ts)
 *
 * 회원이 "Google 에서 불러온 얼굴 사진을 삭제하고 기본 글자 아이콘으로 보여 달라"고
 * 요청하면 운영자가 D1 에서 users.avatar = NULL 로 지운다. 그 뒤 코드 쪽에서
 *   ① 다음 Google 로그인에도 사진이 다시 저장되지 않고(INSERT OR IGNORE 유지)
 *   ② 로그인 세션은 로그인 시 DB 의 avatar 를 다시 읽어 발급되고
 *   ③ avatar 가 비면 헤더가 이름 첫 글자 아이콘으로 폴백하며
 *   ④ 비로그인 공개 API(/api/tools/reviews) 응답에 아바타·이메일이 실리지 않는다
 * 를 고정한다. 라우트 핸들러는 `cloudflare:workers` 를 import 하므로 Node 에서 직접
 * 실행할 수 없어, 기존 계약 테스트처럼 소스 계약을 검증한다.
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';

const ROOT = join(import.meta.dirname ?? process.cwd(), '../..');
const read = (rel: string) => readFileSync(join(ROOT, rel), 'utf8');

const callback = read('src/pages/api/auth/callback/google.ts');
const layout = read('src/layouts/Layout.astro');
const reviewsApi = read('src/pages/api/tools/reviews.ts');

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) out.push(...sourceFiles(full));
    else if (/\.(ts|astro)$/.test(name)) out.push(relative(ROOT, full).split(sep).join('/'));
  }
  return out;
}

test('구글 로그인: 기존 회원의 avatar 는 INSERT OR IGNORE 로 유지되고 덮어쓰지 않는다', () => {
  assert.ok(callback.includes('INSERT OR IGNORE INTO users (google_id, email, name, avatar)'),
    'INSERT OR IGNORE 가 없어졌다 — avatar 삭제 후 재로그인 시 Google 사진이 다시 저장된다');
  assert.ok(!/UPDATE\s+users\s+SET[^`]*\bavatar\b/i.test(callback),
    '로그인 콜백이 avatar 를 UPDATE 한다');
  assert.ok(!/ON\s+CONFLICT[^`]*\bavatar\b\s*=\s*excluded\.avatar/i.test(callback),
    'UPSERT 가 avatar 를 덮어쓴다');
});

test('구글 로그인: 세션은 로그인 직후 DB 에서 다시 읽은 avatar 를 쓴다', () => {
  const selectIdx = callback.indexOf('SELECT id, name, email, avatar, role FROM users WHERE google_id = ?');
  const signIdx = callback.indexOf('signSession(dbUser');
  assert.ok(selectIdx > 0, 'dbUser 재조회 SELECT 가 없다');
  assert.ok(signIdx > selectIdx, 'session 이 DB 재조회보다 먼저 발급된다 — avatar=NULL 이 세션에 반영되지 않는다');
  assert.ok(callback.includes('.bind(user.id).first()'), 'google_id 바인딩이 없다');
});

test('헤더: avatar 가 없으면 이름 첫 글자 아이콘으로 폴백한다 (데스크톱·모바일 2곳)', () => {
  assert.equal((layout.match(/currentUser\.avatar \?/g) || []).length, 2,
    '헤더 avatar 분기가 2곳이 아니다');
  assert.equal((layout.match(/currentUser\.name\.charAt\(0\)\.toUpperCase\(\)/g) || []).length, 4,
    '기본 글자 아이콘 분기가 4곳이 아니다');
  assert.equal((layout.match(/onerror="this\.remove\(\)"/g) || []).length, 2,
    '사진 로드 실패 시 제거(onerror) 가 2곳이 아니다');
});

test('공개 리뷰 API: 응답 SQL 에 아바타·작성자 이메일이 없다', () => {
  const sqlStart = reviewsApi.indexOf('SELECT');
  const sqlEnd = reviewsApi.indexOf('.bind(', sqlStart);
  assert.ok(sqlStart > 0 && sqlEnd > sqlStart, '리뷰 SELECT SQL 을 찾지 못했다');
  const sql = reviewsApi.slice(sqlStart, sqlEnd);
  assert.ok(/\bu\.name as author\b/.test(sql), '작성자 이름은 유지해야 한다');
  assert.ok(!/\bavatar\b/i.test(sql), '공개 리뷰 API 가 avatar 를 반환한다');
  assert.ok(!/\bauthor_email\b/i.test(sql), '공개 리뷰 API 가 작성자 이메일을 반환한다');
  assert.ok(!/\bp\.\*/.test(sql), 'p.* 는 author_email·preview_content 등 비공개 컬럼까지 반환한다');
});

test('src 전역: avatar 컬럼을 SQL 로 읽는 곳은 로그인 콜백 한 곳뿐이다', () => {
  const hits: string[] = [];
  for (const rel of sourceFiles(join(ROOT, 'src'))) {
    const src = read(rel);
    const sql = (src.match(/`[^`]*`/g) || []).join('\n');
    if (/\bavatar\b/i.test(sql) || /\.avatar\b/.test(src)) hits.push(rel);
  }
  assert.deepEqual(hits.sort(), [
    'src/layouts/Layout.astro',
    'src/pages/api/auth/callback/google.ts',
  ]);
});
