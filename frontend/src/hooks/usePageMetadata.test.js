import { describe, it, beforeEach, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const INDEXABLE_ROUTES = [
  {
    route: '/',
    component: 'Home.jsx',
    title: 'Penny Wise | Self-Directed Crypto IRAs & Staking',
    description:
      'Explore crypto IRA information, browse cryptocurrency market prices, estimate illustrative APY returns, and contact Penny Wise.',
  },
  {
    route: '/markets',
    component: 'Markets.jsx',
    title: 'Markets | Penny Wise',
    description:
      'Browse cryptocurrency prices, 24-hour changes, trading volume, and market capitalization using search and category filters on Penny Wise.',
  },
  {
    route: '/earn',
    component: 'EarnPage.jsx',
    title: 'Earn | Penny Wise',
    description:
      "Calculate illustrative crypto return estimates by asset and deposit amount using Penny Wise's interactive APY calculator, reference rates table, and email alerts.",
  },
  {
    route: '/contact',
    component: 'ContactPage.jsx',
    title: 'Contact | Penny Wise',
    description:
      'Submit a question or consultation inquiry to the Penny Wise team using the online contact form.',
  },
  {
    route: '/support',
    component: 'SupportPage.jsx',
    title: 'Support | Penny Wise',
    description:
      'Search Penny Wise Help Center articles covering onboarding questions, IRA rollover concepts, custody security overviews, and yield topics.',
  },
  {
    route: '/faq',
    component: 'FaqPage.jsx',
    title: 'FAQ | Penny Wise',
    description:
      'Browse searchable frequently asked questions on crypto IRA concepts, 401(k) rollovers, tax reporting, security, yield rules, and fees.',
  },
  {
    route: '/about',
    component: 'AboutPage.jsx',
    title: 'About | Penny Wise',
    description:
      'Read the Penny Wise overview page covering its stated mission, core principles, security architecture concepts, and contact link.',
  },
  {
    route: '/legal',
    component: 'LegalPage.jsx',
    title: 'Legal | Penny Wise',
    description:
      'Review informational cryptocurrency risk disclosures, non-guarantee notices, and illustrative fee and compliance summaries on Penny Wise.',
  },
  {
    route: '/privacy',
    component: 'PrivacyPage.jsx',
    title: 'Privacy Policy | Penny Wise',
    description:
      'Read the Penny Wise Privacy Policy page outlining stated data collection, usage, security, and privacy contact disclosures.',
  },
  {
    route: '/terms',
    component: 'TermsPage.jsx',
    title: 'Terms of Service | Penny Wise',
    description:
      'Read the Penny Wise Terms of Service page outlining stated usage terms, eligibility notices, non-guarantee rate disclaimers, and liability limits.',
  },
];

// Minimal deterministic DOM + useEffect harness for Node tests without external DOM packages
function createFakeDocument(initialTitle = 'Penny Wise | Self-Directed Crypto IRAs & Staking') {
  const headChildren = [];

  function createFakeElement(tagName) {
    const attrs = {};
    const node = {
      tagName: tagName.toUpperCase(),
      parentNode: null,
      setAttribute(name, value) {
        attrs[name] = String(value);
      },
      getAttribute(name) {
        return Object.prototype.hasOwnProperty.call(attrs, name) ? attrs[name] : null;
      },
      remove() {
        const idx = headChildren.indexOf(node);
        if (idx !== -1) {
          headChildren.splice(idx, 1);
        }
        node.parentNode = null;
      },
    };
    return node;
  }

  function matchesSelector(el, selector) {
    const metaMatch = selector.match(/^meta\[(name|property)="([^"]+)"\]$/);
    if (metaMatch) {
      return el.tagName === 'META' && el.getAttribute(metaMatch[1]) === metaMatch[2];
    }
    const linkMatch = selector.match(/^link\[rel="([^"]+)"\]$/);
    if (linkMatch) {
      return el.tagName === 'LINK' && el.getAttribute('rel') === linkMatch[1];
    }
    return false;
  }

  const head = {
    children: headChildren,
    appendChild(el) {
      el.parentNode = head;
      headChildren.push(el);
      return el;
    },
    removeChild(el) {
      el.remove();
      return el;
    },
  };

  return {
    title: initialTitle,
    head,
    createElement: createFakeElement,
    querySelector(selector) {
      return headChildren.find((el) => matchesSelector(el, selector)) || null;
    },
    querySelectorAll(selector) {
      return headChildren.filter((el) => matchesSelector(el, selector));
    },
  };
}

const effectState = {
  mounted: false,
  deps: undefined,
};

globalThis.__PENNYWISE_PAGE_META_TEST_REACT__ = {
  useEffect(effect, deps) {
    const depsChanged =
      !effectState.mounted ||
      !deps ||
      !effectState.deps ||
      deps.length !== effectState.deps.length ||
      deps.some((dep, i) => !Object.is(dep, effectState.deps[i]));

    if (depsChanged) {
      effectState.mounted = true;
      effectState.deps = deps ? [...deps] : undefined;
      effect();
    }
  },
};

function resetEffectState() {
  effectState.mounted = false;
  effectState.deps = undefined;
}

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === 'react' && context.parentURL?.endsWith('/usePageMetadata.js')) {
      return { url: 'pennywise-meta-test:react', shortCircuit: true };
    }
    return nextResolve(specifier, context);
  },
  load(url, context, nextLoad) {
    if (url === 'pennywise-meta-test:react') {
      return {
        format: 'module',
        shortCircuit: true,
        source: 'export const { useEffect } = globalThis.__PENNYWISE_PAGE_META_TEST_REACT__;',
      };
    }
    return nextLoad(url, context);
  },
});

const {
  DEFAULT_DESCRIPTION,
  DEFAULT_TITLE,
  buildCanonicalUrl,
  normalizeCanonicalPath,
  resolveSiteBaseUrl,
  usePageMetadata,
} = await import('./usePageMetadata.js');

describe('usePageMetadata URL helpers', () => {
  const originalWindow = globalThis.window;

  beforeEach(() => {
    globalThis.window = {
      location: {
        origin: 'https://pennywise-tawny-two.vercel.app',
        pathname: '/',
        search: '',
      },
    };
  });

  afterEach(() => {
    if (originalWindow === undefined) {
      delete globalThis.window;
    } else {
      globalThis.window = originalWindow;
    }
  });

  it('normalizes trailing slashes and removes query strings and hash fragments', () => {
    assert.equal(normalizeCanonicalPath('/'), '/');
    assert.equal(normalizeCanonicalPath('///'), '/');
    assert.equal(normalizeCanonicalPath('/?utm_source=google#hero'), '/');
    assert.equal(normalizeCanonicalPath('/markets/'), '/markets');
    assert.equal(normalizeCanonicalPath('/markets///'), '/markets');
    assert.equal(normalizeCanonicalPath('markets/'), '/markets');
    assert.equal(normalizeCanonicalPath('/markets/?tab=gainers&q=btc#top'), '/markets');
    assert.equal(normalizeCanonicalPath('/earn?asset=ETH'), '/earn');
  });

  it('uses VITE_SITE_URL when configured and falls back cleanly to current origin', () => {
    assert.equal(
      resolveSiteBaseUrl('https://custom.pennywise.test/subpath/'),
      'https://custom.pennywise.test'
    );
    assert.equal(
      buildCanonicalUrl('/markets/?ref=abc', 'https://custom.pennywise.test/'),
      'https://custom.pennywise.test/markets'
    );
    assert.equal(
      buildCanonicalUrl('/', 'https://custom.pennywise.test'),
      'https://custom.pennywise.test/'
    );

    // Falls back to window.location.origin when VITE_SITE_URL is unset, blank, or invalid
    assert.equal(resolveSiteBaseUrl(undefined), 'https://pennywise-tawny-two.vercel.app');
    assert.equal(resolveSiteBaseUrl('   '), 'https://pennywise-tawny-two.vercel.app');
    assert.equal(resolveSiteBaseUrl('not-a-valid-url'), 'https://pennywise-tawny-two.vercel.app');
    assert.equal(
      buildCanonicalUrl('/about/?x=1', ''),
      'https://pennywise-tawny-two.vercel.app/about'
    );
  });

  it('returns empty string safely when neither VITE_SITE_URL nor window.location.origin is present', () => {
    delete globalThis.window;
    assert.equal(resolveSiteBaseUrl(undefined), '');
    assert.equal(buildCanonicalUrl('/markets', undefined), '');
  });
});

describe('usePageMetadata hook DOM behavior', () => {
  const originalDocument = globalThis.document;
  const originalWindow = globalThis.window;

  beforeEach(() => {
    resetEffectState();
    globalThis.document = createFakeDocument();
    globalThis.window = {
      location: {
        origin: 'https://pennywise-tawny-two.vercel.app',
        pathname: '/',
        search: '',
      },
    };
  });

  afterEach(() => {
    resetEffectState();
    if (originalDocument === undefined) {
      delete globalThis.document;
    } else {
      globalThis.document = originalDocument;
    }
    if (originalWindow === undefined) {
      delete globalThis.window;
    } else {
      globalThis.window = originalWindow;
    }
  });

  it('sets unique descriptions, canonical URLs, and Open Graph metadata for all 10 indexable routes', () => {
    const seenDescriptions = new Set();

    for (const item of INDEXABLE_ROUTES) {
      resetEffectState();
      globalThis.document.title = item.title;
      usePageMetadata({
        title: item.title,
        description: item.description,
        path: item.route,
      });

      const expectedUrl = `https://pennywise-tawny-two.vercel.app${item.route}`;

      assert.equal(
        globalThis.document.querySelector('meta[name="description"]').getAttribute('content'),
        item.description
      );
      assert.equal(
        globalThis.document.querySelector('link[rel="canonical"]').getAttribute('href'),
        expectedUrl
      );
      assert.equal(
        globalThis.document.querySelector('meta[property="og:title"]').getAttribute('content'),
        item.title
      );
      assert.equal(
        globalThis.document.querySelector('meta[property="og:description"]').getAttribute('content'),
        item.description
      );
      assert.equal(
        globalThis.document.querySelector('meta[property="og:url"]').getAttribute('content'),
        expectedUrl
      );
      assert.equal(globalThis.document.querySelector('meta[name="robots"]'), null);
      assert.equal(globalThis.document.querySelector('meta[property="og:image"]'), null);
      assert.equal(globalThis.document.querySelector('meta[name="twitter:image"]'), null);

      seenDescriptions.add(item.description);
    }

    assert.equal(seenDescriptions.size, 10);
  });

  it('updates DOM tags in place without creating duplicate meta or canonical nodes', () => {
    usePageMetadata({
      title: 'Markets | Penny Wise',
      description: 'First description',
      path: '/markets/',
      siteUrl: 'https://example.test/',
    });

    resetEffectState();
    usePageMetadata({
      title: 'Earn | Penny Wise',
      description: 'Second description',
      path: '/earn?utm_source=test',
      siteUrl: 'https://example.test/',
    });

    assert.equal(globalThis.document.querySelectorAll('meta[name="description"]').length, 1);
    assert.equal(globalThis.document.querySelectorAll('link[rel="canonical"]').length, 1);
    assert.equal(globalThis.document.querySelectorAll('meta[property="og:url"]').length, 1);
    assert.equal(
      globalThis.document.querySelector('link[rel="canonical"]').getAttribute('href'),
      'https://example.test/earn'
    );
  });

  it('adds noindex and removes canonical on NotFoundPage, then removes noindex and restores canonical on valid routes', () => {
    // 1. Start on valid /markets route
    usePageMetadata({
      title: 'Markets | Penny Wise',
      description: INDEXABLE_ROUTES[1].description,
      path: '/markets',
    });
    assert.equal(
      globalThis.document.querySelector('link[rel="canonical"]').getAttribute('href'),
      'https://pennywise-tawny-two.vercel.app/markets'
    );
    assert.equal(globalThis.document.querySelector('meta[name="robots"]'), null);

    // 2. Navigate to an unknown route (NotFoundPage)
    resetEffectState();
    globalThis.window.location.pathname = '/does-not-exist/';
    globalThis.window.location.search = '?ref=broken';
    usePageMetadata({
      title: 'Page Not Found | Penny Wise',
      description: 'The requested page on Penny Wise could not be found.',
      noindex: true,
    });

    assert.equal(
      globalThis.document.querySelector('meta[name="robots"]').getAttribute('content'),
      'noindex'
    );
    assert.equal(globalThis.document.querySelector('link[rel="canonical"]'), null);
    assert.equal(
      globalThis.document.querySelector('meta[property="og:title"]').getAttribute('content'),
      'Page Not Found | Penny Wise'
    );
    assert.equal(
      globalThis.document.querySelector('meta[property="og:url"]').getAttribute('content'),
      'https://pennywise-tawny-two.vercel.app/does-not-exist'
    );

    // 3. Navigate back to homepage (valid route)
    resetEffectState();
    globalThis.window.location.pathname = '/';
    globalThis.window.location.search = '';
    usePageMetadata({
      title: DEFAULT_TITLE,
      description: DEFAULT_DESCRIPTION,
      path: '/',
    });

    assert.equal(globalThis.document.querySelector('meta[name="robots"]'), null);
    assert.equal(
      globalThis.document.querySelector('link[rel="canonical"]').getAttribute('href'),
      'https://pennywise-tawny-two.vercel.app/'
    );
  });

  it('is a safe no-op when document is undefined', () => {
    delete globalThis.document;
    assert.doesNotThrow(() => {
      usePageMetadata({
        title: 'Markets | Penny Wise',
        description: 'Test description',
        path: '/markets',
      });
    });
  });

  it('verifies all 10 indexable page files and NotFoundPage wire up usePageMetadata accurately', () => {
    const hooksDir = dirname(fileURLToPath(import.meta.url));
    const appSource = readFileSync(resolve(hooksDir, '../App.jsx'), 'utf8');

    for (const { route, component, title, description } of INDEXABLE_ROUTES) {
      assert.ok(appSource.includes(`path="${route}"`), `App.jsx missing route ${route}`);
      const pageSource = readFileSync(resolve(hooksDir, `../pages/${component}`), 'utf8');
      assert.ok(
        pageSource.includes("import { usePageMetadata } from '../hooks/usePageMetadata'"),
        `${component} must import usePageMetadata`
      );
      assert.ok(
        pageSource.includes(`title: '${title}'`),
        `${component} must pass title '${title}'`
      );
      assert.ok(
        pageSource.includes(description),
        `${component} must pass its unique meta description`
      );
      assert.ok(
        pageSource.includes(`path: '${route}'`),
        `${component} must pass path '${route}'`
      );
    }

    const notFoundSource = readFileSync(resolve(hooksDir, '../pages/NotFoundPage.jsx'), 'utf8');
    assert.ok(
      notFoundSource.includes("import { usePageMetadata } from '../hooks/usePageMetadata'"),
      'NotFoundPage.jsx must import usePageMetadata'
    );
    assert.ok(
      notFoundSource.includes(
        'The requested page on Penny Wise could not be found. Return to the homepage or explore cryptocurrency markets.'
      ),
      'NotFoundPage.jsx must pass the approved 404 description'
    );
    assert.ok(
      notFoundSource.includes('noindex: true'),
      'NotFoundPage.jsx must pass noindex: true'
    );

    const indexHtml = readFileSync(resolve(hooksDir, '../../index.html'), 'utf8');
    const descMatches = indexHtml.match(new RegExp(DEFAULT_DESCRIPTION.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'g'));
    assert.equal(
      descMatches?.length,
      3,
      'frontend/index.html description, og:description, and twitter:description must match DEFAULT_DESCRIPTION'
    );
  });
});
