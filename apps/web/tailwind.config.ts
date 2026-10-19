import type { Config } from "tailwindcss";

/**
 * The visual system from the client's design mockups (Vmlab_design/): a warm
 * cream ground, white rounded cards, deep navy ink, and a violet accent used
 * for primary actions, selection and the full stop that closes every page
 * title. Tokens live here so pages say what a thing *is* (`bg-cream`,
 * `text-ink-muted`) rather than repeating hex values.
 */
export default {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        cream: { DEFAULT: "#F7F3EE", deep: "#EFE9E2" },
        ink: { DEFAULT: "#1B1E3C", soft: "#3A3D5C", muted: "#6E6A75", faint: "#9C97A3" },
        line: { DEFAULT: "#E9E2DA", strong: "#D9D0C6" },
        violet: {
          50: "#F5F2FE",
          100: "#EFEAFB",
          200: "#DCD3F7",
          300: "#BFB0F0",
          400: "#9B85E6",
          500: "#7457DD",
          600: "#5B3FD9",
          700: "#4A32B8",
          800: "#3D2C9E",
          900: "#2B2070",
        },
        lavender: "#EFEAFB",
        // One colour per specialist perspective. The PRD (7.1) requires the
        // three sections be visually distinct without implying a hierarchy, so
        // these are equal in weight and saturation rather than ranked, and
        // tuned to sit on the cream ground without competing with the violet.
        creative: "#7C4DDB",
        psychology: "#1E8A9E",
        commercial: "#C2602A",
      },
      fontFamily: {
        sans: ["var(--font-sans)", "ui-sans-serif", "system-ui", "sans-serif"],
        display: ["var(--font-display)", "Georgia", "serif"],
      },
      borderRadius: {
        card: "1.25rem",
        field: "0.875rem",
      },
      boxShadow: {
        card: "0 1px 2px rgba(27, 30, 60, 0.04), 0 8px 24px -12px rgba(27, 30, 60, 0.10)",
        glow: "0 10px 28px -8px rgba(91, 63, 217, 0.55)",
      },
      backgroundImage: {
        "brand-gradient": "linear-gradient(100deg, #3D2C9E 0%, #5B3FD9 45%, #8B5CF6 100%)",
      },
    },
  },
  plugins: [],
} satisfies Config;
