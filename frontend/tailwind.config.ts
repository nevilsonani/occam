import type { Config } from "tailwindcss";

/**
 * The console's design tokens.
 *
 * Two rules hold this together:
 *
 * 1. Colours are named by *meaning*, not hue, so a palette change cannot
 *    silently invert what "refutes" looks like.
 * 2. Elevation is declared exactly once per surface. A card gets a border; an
 *    overlay gets a shadow. A 1px border sitting under a wide soft shadow is
 *    the hallmark of a UI assembled from defaults rather than designed.
 */
const config: Config = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: {
          DEFAULT: "#11161d",
          soft: "#2b3440",
          muted: "#636e7e",
          faint: "#8b95a3",
        },
        paper: {
          DEFAULT: "#f5f6f8",
          raised: "#ffffff",
          sunken: "#eef0f3",
          line: "#e1e5ea",
          "line-soft": "#edf0f3",
        },
        // The sidebar is a second neutral layer, cooler than the content
        // canvas, so the two never read as the same plane.
        rail: {
          DEFAULT: "#0e131a",
          raised: "#171d26",
          line: "#232b36",
        },
        brand: {
          DEFAULT: "#3b5bdb",
          deep: "#2f49ae",
          soft: "#7b92e8",
          wash: "#eef1fd",
        },
        // Verdict and evidence polarity.
        supports: { DEFAULT: "#18794e", soft: "#3aa675", wash: "#e7f5ed" },
        refutes: { DEFAULT: "#b4341f", soft: "#d4654f", wash: "#fdecea" },
        caution: { DEFAULT: "#92610a", soft: "#c08b2e", wash: "#fdf3e2" },
      },
      fontFamily: {
        sans: ["var(--font-sans)", "ui-sans-serif", "system-ui", "sans-serif"],
        mono: ["var(--font-mono)", "ui-monospace", "SFMono-Regular", "monospace"],
      },
      /**
       * A fixed scale, not a fluid one. Operators read this at a consistent
       * DPI on a desktop; a heading that shrinks inside a panel looks worse,
       * not more responsive. Steps are close together (~1.2) because a console
       * has far more type elements than a marketing page and exaggerated
       * contrast just makes noise.
       */
      fontSize: {
        "2xs": ["0.6875rem", { lineHeight: "1rem", letterSpacing: "0.005em" }],
        xs: ["0.75rem", { lineHeight: "1.125rem" }],
        sm: ["0.8125rem", { lineHeight: "1.3125rem" }],
        base: ["0.875rem", { lineHeight: "1.5rem" }],
        lg: ["1rem", { lineHeight: "1.5rem", letterSpacing: "-0.011em" }],
        xl: ["1.1875rem", { lineHeight: "1.625rem", letterSpacing: "-0.016em" }],
        "2xl": ["1.4375rem", { lineHeight: "1.875rem", letterSpacing: "-0.021em" }],
        "3xl": ["1.75rem", { lineHeight: "2.125rem", letterSpacing: "-0.026em" }],
      },
      boxShadow: {
        // Offset and blur, never a zero-offset halo.
        pop: "0 4px 12px -2px rgb(17 22 29 / 0.10), 0 2px 4px -3px rgb(17 22 29 / 0.08)",
        float:
          "0 16px 40px -12px rgb(17 22 29 / 0.20), 0 4px 10px -6px rgb(17 22 29 / 0.10)",
      },
      borderRadius: {
        card: "0.75rem",
      },
      maxWidth: {
        // Prose inside the console. Narrative verdicts are the only long-form
        // text here and they were running at ~120 characters.
        measure: "72ch",
      },
      transitionTimingFunction: {
        out: "cubic-bezier(0.16, 1, 0.3, 1)",
      },
      keyframes: {
        "rise-in": {
          from: { opacity: "0", transform: "translateY(4px)" },
          to: { opacity: "1", transform: "translateY(0)" },
        },
        sheen: {
          from: { backgroundPosition: "200% 0" },
          to: { backgroundPosition: "-200% 0" },
        },
      },
      animation: {
        "rise-in": "rise-in 220ms cubic-bezier(0.16, 1, 0.3, 1) both",
        sheen: "sheen 1.4s linear infinite",
      },
    },
  },
  plugins: [],
};

export default config;
