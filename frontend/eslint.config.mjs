// Flat config. `next lint` was removed in Next 16, so ESLint is invoked
// directly and the Next presets are composed in here as the flat config arrays
// they are -- feeding them back through FlatCompat makes its config-validator
// recurse into the plugin objects and throw.
import next from "eslint-config-next/core-web-vitals";
import nextTypeScript from "eslint-config-next/typescript";

const config = [
  { ignores: [".next/**", "node_modules/**", "next-env.d.ts"] },
  ...next,
  ...nextTypeScript,
  {
    rules: {
      // An `any` in the API client is how a confidence score silently becomes
      // a string, so these are raised from the preset's `warn`.
      "@typescript-eslint/no-explicit-any": "error",
      "@typescript-eslint/no-unused-vars": ["error", { argsIgnorePattern: "^_" }],
    },
  },
];

export default config;
