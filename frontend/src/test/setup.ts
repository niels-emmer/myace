import '@testing-library/jest-dom/vitest';
import { configure } from '@testing-library/react';
import { vi } from 'vitest';

// Testing Library's findBy*/waitFor default to a 1s wait. Several pages chain
// 3-4 async hops (auth -> queries -> a dependent query -> render) and, on a
// loaded CI runner with test files running in parallel workers, that can
// exceed 1s even though nothing is wrong — OrchestratorBuilder's "saves the
// generated artifact" test failed that way once in CI and passed on re-run.
// Passing tests return as soon as the element appears, so a larger ceiling
// costs nothing; only a genuinely broken test takes longer to fail.
configure({ asyncUtilTimeout: 5000 });

// jsdom doesn't implement matchMedia, but ThemeProvider (and anything else
// reading prefers-color-scheme) calls it on mount. Default to light.
Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })),
});
