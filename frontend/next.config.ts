import type { NextConfig } from "next";

const dev = process.env.NODE_ENV !== "production";
const apiOrigin = new URL(process.env.NEXT_PUBLIC_API_BASE ?? "http://localhost:8000").origin;

// Content Security Policy. Scripts and the ONNX runtime come only from this site; the search
// model's files come from Hugging Face (huggingface.co redirects to its *.hf.co / *.huggingface.co
// storage hosts). 'wasm-unsafe-eval' lets WebAssembly compile without allowing JS eval.
// 'unsafe-inline' for scripts is needed by Next's inline bootstrap without per-request nonces
// (which would make every page dynamic); the app renders no user HTML (no dangerouslySetInnerHTML).
// Development adds 'unsafe-eval' and the HMR websocket for Next's dev server only.
const csp = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'${dev ? " 'unsafe-eval'" : ""}`,
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data:",
  "font-src 'self'",
  [
    "connect-src 'self'",
    apiOrigin,
    "https://huggingface.co",
    "https://*.huggingface.co",
    "https://*.hf.co",
    ...(dev ? ["ws:"] : []),
  ].join(" "),
  "worker-src 'self' blob:",
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'self'",
  "frame-ancestors 'none'",
].join("; ");

const securityHeaders = [
  { key: "Content-Security-Policy", value: csp },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "Referrer-Policy", value: "no-referrer" },
  { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
  { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=(), payment=(), usb=()" },
  { key: "Strict-Transport-Security", value: "max-age=31536000; includeSubDomains" },
];

const nextConfig: NextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  async headers() {
    return [
      { source: "/:path*", headers: securityHeaders },
      // The runtime files are versioned by the onnxruntime-web package, not by file name.
      { source: "/ort/:file*", headers: [{ key: "Cache-Control", value: "public, max-age=86400" }] },
    ];
  },
};

export default nextConfig;
