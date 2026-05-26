/** @type {import('next').NextConfig} */
const nextConfig = {
  // Turbopack WASM support (Next.js 16+ default bundler)
  // onnxruntime-web loads .wasm files dynamically via URL — no bundler processing needed.
  // The files are served as static assets from /public/vad/.
  turbopack: {},
};

export default nextConfig;
