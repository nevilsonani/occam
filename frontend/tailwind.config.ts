import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: { DEFAULT: "#11161d", soft: "#2b3440", muted: "#6b7684" },
        paper: { DEFAULT: "#f6f7f9", line: "#e4e7ec" },
        brand: { DEFAULT: "#3b5bdb", deep: "#2f49ae", wash: "#eef1fd" },
        // Verdict and polarity colours. Named by meaning rather than hue so a
        // palette change cannot silently invert what "refutes" looks like.
        supports: { DEFAULT: "#1f8a4c", wash: "#e8f6ed" },
        refutes: { DEFAULT: "#b4341f", wash: "#fdecea" },
        caution: { DEFAULT: "#9a6508", wash: "#fdf3e2" },
      },
      fontFamily: {
        sans: ["ui-sans-serif", "system-ui", "-apple-system", "Segoe UI", "sans-serif"],
        mono: ["ui-monospace", "SFMono-Regular", "Menlo", "Consolas", "monospace"],
      },
    },
  },
  plugins: [],
};

export default config;
