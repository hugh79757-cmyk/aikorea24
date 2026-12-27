export const prerender = false;

import { env } from 'cloudflare:workers';
import type { APIRoute } from 'astro';

export const GET: APIRoute = async ({ request, locals }) => {
  const db = env.DB;
  if (!db) return new Response(JSON.stringify({ reviews: [], avgRating: 0 }), { status: 200 });

  const url = new URL(request.url);
  const toolIndex = url.searchParams.get('tool_index');
  if (!toolIndex) return new Response(JSON.stringify({ reviews: [], avgRating: 0 }), { status: 200 });

  try {
    // AIK24-AVATAR-01: 로그인 없이 호출 가능한 공개 엔드포인트다.
    // 프로필 사진(avatar)과 작성자 이메일(author_email)은 응답에 싣지 않는다.
    // p.* 를 쓰면 posts.author_email·preview_content 같은 비공개 컬럼까지 함께 나간다.
    const reviewResult = await db.prepare(`
      SELECT p.id, p.user_id, p.tool_id, p.title, p.content, p.category, p.rating, p.created_at, p.updated_at,
        u.name as author
      FROM posts p
      JOIN users u ON p.user_id = u.id
      WHERE p.tool_id = ? AND p.category = 'review'
      ORDER BY p.created_at DESC
      LIMIT 10
    `).bind(parseInt(toolIndex)).all();

    const reviews = reviewResult?.results || [];
    const total = reviews.reduce((sum: number, r: any) => sum + (r.rating || 5), 0);
    const avgRating = reviews.length > 0 ? Math.round(total / reviews.length * 10) / 10 : 0;

    return new Response(JSON.stringify({ reviews, avgRating }), { status: 200 });
  } catch (e) {
    console.error('Reviews fetch error:', e);
    return new Response(JSON.stringify({ reviews: [], avgRating: 0 }), { status: 200 });
  }
};
