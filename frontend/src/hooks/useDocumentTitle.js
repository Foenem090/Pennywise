import { useEffect } from 'react';

const DEFAULT_TITLE = 'Penny Wise | Self-Directed Crypto IRAs & Staking';

export function useDocumentTitle(title) {
  useEffect(() => {
    if (typeof document === 'undefined') return;
    document.title = title?.trim() || DEFAULT_TITLE;
  }, [title]);
}
