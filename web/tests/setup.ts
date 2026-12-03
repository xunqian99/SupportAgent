import "@testing-library/jest-dom/vitest";
import { vi } from "vitest";
Object.defineProperty(window, "matchMedia", {
  value: vi
    .fn()
    .mockImplementation(() => ({
      matches: false,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
});
global.ResizeObserver = class {
  observe() {}
  unobserve() {}
  disconnect() {}
};

if (!URL.createObjectURL) {
  URL.createObjectURL = () => "blob:test";
}
if (!URL.revokeObjectURL) {
  URL.revokeObjectURL = () => undefined;
}

const nativeGetComputedStyle = window.getComputedStyle.bind(window);
window.getComputedStyle = ((element: Element, pseudoElement?: string | null) => {
  if (pseudoElement) return { width: "0px", height: "0px" } as CSSStyleDeclaration;
  return nativeGetComputedStyle(element);
}) as typeof window.getComputedStyle;
