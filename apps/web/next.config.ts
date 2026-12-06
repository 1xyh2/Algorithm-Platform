import type { NextConfig } from "next";

const apiInternalUrl = process.env.API_INTERNAL_URL?.trim().replace(/\/+$/, "");

const nextConfig: NextConfig = {
  output: "standalone",
  experimental: { authInterrupts: true },
  poweredByHeader: false,
  async rewrites() {
    if (!apiInternalUrl || process.env.NODE_ENV === "production") {
      return [];
    }
    return [
      {
        source: "/api/v1/:path*",
        destination: `${apiInternalUrl}/api/v1/:path*`,
      },
    ];
  },
};

export default nextConfig;
