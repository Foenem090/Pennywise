import { describe, it, beforeEach, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const DEFAULT_TITLE = 'Penny Wise | Self-Directed Crypto IRAs & Staking';

const ROUTE_TITLES = [
  { route: '/', component: 'Home.jsx', title: 'Penny Wise | Self-Directed Crypto IRAs & Staking' },
  { route: '/markets', component: 'Markets.jsx', title: 'Markets | Penny Wise' },
  { route: '/earn', component: 'EarnPage.jsx', title: 'Earn | Penny Wise' },
  { route: '/contact', component: 'ContactPage.jsx', title: 'Contact | Penny Wise' },
  { route: '/support', component: 'SupportPage.jsx', title: 'Support | Penny Wise' },
  { route: '/faq', component: 'FaqPage.jsx', title: 'FAQ | Penny Wise' },
  { route: '/about', component: 'AboutPage.jsx', title: 'About | Penny Wise' },
  { route: '/legal', component: 'LegalPage.jsx', title: 'Legal | Penny Wise' },
  { route: '/privacy', component: 'PrivacyPage.jsx', title: 'Privacy Policy | Penny Wise' },
  { route: '/terms', component: 'TermsPage.jsx', title: 'Terms of Service | Penny Wise' },
  { route: '*', component: 'NotFoundPage.jsx', title: 'Page Not Found | Penny Wise' },
];

// Minimal deterministic useEffect harness for testing the hook in Node without external DOM packages
const effectState = {
  mounted: false,
  deps: undefined,
  cleanup: undefined,
  runCount: 0,
  unmountCleanupCount: 0,
};

globalThis.__PENNYWISE_TEST_REACT__ = {
  useEffect(effect, deps) {
    const depsChanged =
      !effectState.mounted ||
      !deps ||
      !effectState.deps ||
      deps.length !== effectState.deps.length ||
      deps.some((dep, i) => !Object.is(dep, effectState.deps[i]));

    if (depsChanged) {
      if (typeof effectState.cleanup === 'function') {
        effectState.cleanup();
      }
      effectState.mounted = true;
      effectState.deps = deps ? [...deps] : undefined;
      effectState.cleanup = effect();
      effectState.runCount += 1;
    }
  },
};

function unmountActiveComponent() {
  if (typeof effectState.cleanup === 'function') {
    effectState.cleanup();
    effectState.unmountCleanupCount += 1;
  }
  effectState.mounted = false;
  effectState.deps = undefined;
  effectState.cleanup = undefined;
}

function resetHookState() {
  effectState.mounted = false;
  effectState.deps = undefined;
  effectState.cleanup = undefined;
  effectState.runCount = 0;
  effectState.unmountCleanupCount = 0;
}

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === 'react' && context.parentURL?.endsWith('/useDocumentTitle.js')) {
      return { url: 'pennywise-test:react', shortCircuit: true };
    }
    return nextResolve(specifier, context);
  },
  load(url, context, nextLoad) {
    if (url === 'pennywise-test:react') {
      return {
        format: 'module',
        shortCircuit: true,
        source: 'export const { useEffect } = globalThis.__PENNYWISE_TEST_REACT__;',
      };
    }
    return nextLoad(url, context);
  },
});

const { useDocumentTitle } = await import('./useDocumentTitle.js');

describe('useDocumentTitle', () => {
  const originalDocument = globalThis.document;

  beforeEach(() => {
    resetHookState();
    globalThis.document = { title: DEFAULT_TITLE };
  });

  afterEach(() => {
    resetHookState();
    if (originalDocument === undefined) {
      delete globalThis.document;
    } else {
      globalThis.document = originalDocument;
    }
  });

  it('sets the expected document.title for all 11 route titles', () => {
    for (const { title } of ROUTE_TITLES) {
      unmountActiveComponent();
      useDocumentTitle(title);
      assert.equal(globalThis.document.title, title);
    }
  });

  it('updates document.title across client-side navigation and avoids redundant updates on same title', () => {
    useDocumentTitle('Markets | Penny Wise');
    assert.equal(globalThis.document.title, 'Markets | Penny Wise');
    assert.equal(effectState.runCount, 1);

    // Re-rendering the same route/title should not re-run the effect
    useDocumentTitle('Markets | Penny Wise');
    assert.equal(effectState.runCount, 1);

    // Navigating to a new page updates the title
    unmountActiveComponent();
    useDocumentTitle('Earn | Penny Wise');
    assert.equal(globalThis.document.title, 'Earn | Penny Wise');
    assert.equal(effectState.runCount, 2);
  });

  it('does not register an unmount cleanup that resets title and restores titles on Back/Forward navigation', () => {
    // Visit / -> /markets -> /earn
    useDocumentTitle(DEFAULT_TITLE);
    assert.equal(globalThis.document.title, DEFAULT_TITLE);
    assert.equal(effectState.cleanup, undefined);

    unmountActiveComponent();
    assert.equal(effectState.unmountCleanupCount, 0);
    useDocumentTitle('Markets | Penny Wise');
    assert.equal(globalThis.document.title, 'Markets | Penny Wise');

    unmountActiveComponent();
    useDocumentTitle('Earn | Penny Wise');
    assert.equal(globalThis.document.title, 'Earn | Penny Wise');

    // Simulate Browser Back (/earn -> /markets)
    unmountActiveComponent();
    assert.equal(globalThis.document.title, 'Earn | Penny Wise');
    useDocumentTitle('Markets | Penny Wise');
    assert.equal(globalThis.document.title, 'Markets | Penny Wise');

    // Simulate Browser Back (/markets -> /)
    unmountActiveComponent();
    useDocumentTitle(DEFAULT_TITLE);
    assert.equal(globalThis.document.title, DEFAULT_TITLE);

    // Simulate Browser Forward (/ -> /markets)
    unmountActiveComponent();
    useDocumentTitle('Markets | Penny Wise');
    assert.equal(globalThis.document.title, 'Markets | Penny Wise');
  });

  it('falls back to the default title when input is empty, whitespace-only, or nullish', () => {
    for (const invalidTitle of ['', '   ', '\t\n', null, undefined]) {
      unmountActiveComponent();
      globalThis.document.title = 'Previous Page | Penny Wise';
      useDocumentTitle(invalidTitle);
      assert.equal(globalThis.document.title, DEFAULT_TITLE);
    }
  });

  it('trims leading and trailing whitespace on non-empty titles', () => {
    useDocumentTitle('  About | Penny Wise  ');
    assert.equal(globalThis.document.title, 'About | Penny Wise');
  });

  it('is a safe no-op when document is undefined', () => {
    delete globalThis.document;
    assert.doesNotThrow(() => {
      useDocumentTitle('Markets | Penny Wise');
    });
  });

  it('verifies all 11 page components and App routes match the expected title mapping', () => {
    const hooksDir = dirname(fileURLToPath(import.meta.url));
    const appSource = readFileSync(resolve(hooksDir, '../App.jsx'), 'utf8');

    for (const { route, component, title } of ROUTE_TITLES) {
      assert.ok(
        appSource.includes(`path="${route}"`),
        `App.jsx must define route path="${route}"`
      );

      const pageSource = readFileSync(resolve(hooksDir, `../pages/${component}`), 'utf8');
      assert.ok(
        pageSource.includes("import { useDocumentTitle } from '../hooks/useDocumentTitle'"),
        `${component} must import useDocumentTitle`
      );
      assert.ok(
        pageSource.includes(`useDocumentTitle('${title}')`),
        `${component} must call useDocumentTitle('${title}')`
      );
    }
  });
});
