import { useEffect } from 'react';

export const DEFAULT_TITLE = 'Penny Wise | Self-Directed Crypto IRAs & Staking';
export const DEFAULT_DESCRIPTION =
  'Explore crypto IRA information, browse cryptocurrency market prices, estimate illustrative APY returns, and contact Penny Wise.';

export function resolveSiteBaseUrl(configuredSiteUrl = import.meta.env?.VITE_SITE_URL) {
  const trimmedConfig = typeof configuredSiteUrl === 'string' ? configuredSiteUrl.trim() : '';
  if (trimmedConfig) {
    try {
      return new URL(trimmedConfig).origin;
    } catch {
      // Ignore invalid VITE_SITE_URL and fall back to window.location.origin
    }
  }

  if (
    typeof window !== 'undefined' &&
    window.location?.origin &&
    window.location.origin !== 'null'
  ) {
    try {
      return new URL(window.location.origin).origin;
    } catch {
      // Ignore malformed window origin
    }
  }

  return '';
}

export function normalizeCanonicalPath(rawPath) {
  let path = typeof rawPath === 'string' ? rawPath.trim() : '';

  if (!path && typeof window !== 'undefined' && window.location?.pathname) {
    path = window.location.pathname;
  }

  if (!path) {
    return '/';
  }

  // Strip query parameters and hash fragments
  const [withoutHash] = path.split('#');
  const [withoutQuery] = withoutHash.split('?');

  let normalized = withoutQuery.trim();
  if (!normalized || normalized === '/') {
    return '/';
  }

  // If a full URL is provided, extract only its pathname
  if (/^https?:\/\//i.test(normalized)) {
    try {
      normalized = new URL(normalized).pathname || '/';
    } catch {
      // Keep original string if URL parsing fails
    }
  }

  if (!normalized.startsWith('/')) {
    normalized = `/${normalized}`;
  }

  normalized = normalized.replace(/\/{2,}/g, '/').replace(/\/+$/, '');
  return normalized || '/';
}

export function buildCanonicalUrl(path, configuredSiteUrl) {
  const baseUrl = resolveSiteBaseUrl(configuredSiteUrl);
  if (!baseUrl) {
    return '';
  }
  const normalizedPath = normalizeCanonicalPath(path);
  return `${baseUrl}${normalizedPath}`;
}

function upsertHeadTag(selector, tagName, attributes) {
  if (typeof document === 'undefined' || !document.head) return;
  let element = document.querySelector(selector);
  if (!element) {
    element = document.createElement(tagName);
    document.head.appendChild(element);
  }
  for (const [key, value] of Object.entries(attributes)) {
    element.setAttribute(key, value);
  }
}

function removeHeadTag(selector) {
  if (typeof document === 'undefined') return;
  const element = document.querySelector(selector);
  if (!element) return;
  if (typeof element.remove === 'function') {
    element.remove();
  } else if (element.parentNode) {
    element.parentNode.removeChild(element);
  }
}

export function usePageMetadata({
  title,
  description,
  path,
  noindex = false,
  siteUrl,
} = {}) {
  useEffect(() => {
    if (typeof document === 'undefined') return;

    const resolvedTitle = title?.trim() || document.title?.trim() || DEFAULT_TITLE;
    const resolvedDescription = description?.trim() || DEFAULT_DESCRIPTION;
    const resolvedUrl = buildCanonicalUrl(path, siteUrl);

    const metaUpdates = [
      ['name', 'description', resolvedDescription],
      ['property', 'og:title', resolvedTitle],
      ['property', 'og:description', resolvedDescription],
      ['name', 'twitter:title', resolvedTitle],
      ['name', 'twitter:description', resolvedDescription],
    ];

    if (resolvedUrl) {
      metaUpdates.push(['property', 'og:url', resolvedUrl]);
    }

    for (const [attrName, attrValue, content] of metaUpdates) {
      upsertHeadTag(`meta[${attrName}="${attrValue}"]`, 'meta', {
        [attrName]: attrValue,
        content,
      });
    }

    if (noindex) {
      removeHeadTag('link[rel="canonical"]');
      upsertHeadTag('meta[name="robots"]', 'meta', {
        name: 'robots',
        content: 'noindex',
      });
    } else {
      removeHeadTag('meta[name="robots"]');
      if (resolvedUrl) {
        upsertHeadTag('link[rel="canonical"]', 'link', {
          rel: 'canonical',
          href: resolvedUrl,
        });
      } else {
        removeHeadTag('link[rel="canonical"]');
      }
    }
  }, [title, description, path, noindex, siteUrl]);
}
