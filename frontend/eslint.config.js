import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";
import tseslint from "typescript-eslint";

// Class strings are checked as plain text, so the design scale (design.md §3.2) holds for new code.
const SIZE =
  "(^|[^\\w-])text-\\[(length:)?(?!(11|12|13|14|16|20|28|32|36)px\\])[0-9.]+(px|r?em)\\]";
const SIZE_NAME = "(^|[^\\w-])text-(lg|[2-9]xl)($|[^\\w-])";
const WEIGHT = "(^|[^\\w-])font-(\\[[0-9]|(bold|extrabold|black|light|extralight|thin)($|[^\\w-]))";
const TRACKING = "(^|[^\\w-])(-tracking-|tracking-(\\[-|(tight|tighter)($|[^\\w-])))";

const forbid = (re, message) => [
  { selector: `Literal[value=/${re}/]`, message },
  { selector: `TemplateElement[value.raw=/${re}/]`, message },
];

export default tseslint.config(
  { ignores: ["dist", "dist-e2e", "playwright-report", "test-results", "src/schema.d.ts"] },
  js.configs.recommended,
  tseslint.configs.recommended,
  reactHooks.configs.flat.recommended,
  { languageOptions: { globals: globals.browser } },
  {
    files: ["src/**/*.tsx"],
    rules: {
      "no-restricted-syntax": [
        "error",
        ...forbid(
          SIZE,
          "Font size off the scale: use 11 (small print, see design.md §3.2), 12, 13, 14, 16, 20, 28, 32 or 36 px (design.md §3.2).",
        ),
        ...forbid(
          SIZE_NAME,
          "Tailwind size off the scale: text-xs, text-sm, text-base and text-xl are on it (design.md §3.2).",
        ),
        ...forbid(
          WEIGHT,
          "Weights are 400, 500 and 600 only: font-normal, font-medium, font-semibold (design.md §3.2).",
        ),
        ...forbid(TRACKING, "No negative letter spacing below display size (design.md §3.2)."),
      ],
    },
  },
);
