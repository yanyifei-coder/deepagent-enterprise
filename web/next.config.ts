import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // 关闭 Next 内置压缩：gzip 会把 /runs 的 SSE 流缓冲到结束才一次性下发，
  // 导致前端失去流式效果。上游 FastAPI 不压缩，SSE 需要逐 chunk 透传。
  compress: false,
  async rewrites() {
    return [
      {
        source: "/api/:path*",
        destination: `${process.env.API_BASE_URL ?? "http://127.0.0.1:8000"}/api/:path*`,
      },
    ];
  },
  cacheComponents: true,
  partialPrefetching: true,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
