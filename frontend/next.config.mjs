/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  // The console renders operator-supplied service names and log text. It never
  // needs to load anything from anywhere, so the headers say so.
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Referrer-Policy", value: "no-referrer" },
        ],
      },
    ];
  },
};

export default nextConfig;
