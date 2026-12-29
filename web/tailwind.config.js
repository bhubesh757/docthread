/** DocThread design tokens live in src/index.css as CSS variables; Tailwind maps names to them. */
const v = (name) => `hsl(var(--${name}) / <alpha-value>)`;

/** @type {import('tailwindcss').Config} */
export default {
  darkMode: "class",
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: ["'Inter Variable'", "Inter", "ui-sans-serif", "system-ui", "sans-serif"],
        mono: ["ui-monospace", "SFMono-Regular", "Menlo", "monospace"],
      },
      colors: {
        bg: v("bg"),
        fg: v("fg"),
        muted: { DEFAULT: v("muted"), fg: v("muted-fg") },
        card: v("card"),
        border: v("border"),
        ring: v("ring"),
        primary: { DEFAULT: v("primary"), fg: v("primary-fg"), soft: v("primary-soft") },
        accent: v("accent"),
        success: v("success"),
        warning: v("warning"),
        danger: v("danger"),
        sidebar: v("sidebar"),
      },
      borderRadius: { xl: "0.875rem", "2xl": "1.125rem" },
      boxShadow: {
        card: "0 1px 2px hsl(var(--shadow) / 0.06), 0 1px 3px hsl(var(--shadow) / 0.08)",
        pop: "0 10px 30px -10px hsl(var(--shadow) / 0.35), 0 4px 10px -6px hsl(var(--shadow) / 0.2)",
      },
      keyframes: {
        "fade-in": { from: { opacity: "0", transform: "translateY(4px)" }, to: { opacity: "1", transform: "none" } },
        "slide-in": { from: { transform: "translateX(100%)" }, to: { transform: "none" } },
        blink: { "0%,100%": { opacity: "1" }, "50%": { opacity: "0" } },
      },
      animation: {
        "fade-in": "fade-in 160ms ease-out",
        "slide-in": "slide-in 220ms cubic-bezier(.2,.8,.2,1)",
        blink: "blink 1s step-end infinite",
      },
    },
  },
  plugins: [],
};
