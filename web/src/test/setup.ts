import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

const browser = typeof window !== "undefined";

afterEach(() => {
  if (!browser) return; // files marked `@vitest-environment node` have no DOM
  cleanup();
  sessionStorage.clear();
  localStorage.clear();
});

// jsdom lacks these browser APIs used by the app shell.
if (browser && !window.matchMedia) {
  Object.defineProperty(window, "matchMedia", {
    value: (query: string) => ({
      matches: false,
      media: query,
      addEventListener: () => {},
      removeEventListener: () => {},
      addListener: () => {},
      removeListener: () => {},
      onchange: null,
      dispatchEvent: () => false,
    }),
  });
}
if (browser && !Element.prototype.scrollIntoView) Element.prototype.scrollIntoView = () => {};
