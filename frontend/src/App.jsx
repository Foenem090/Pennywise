import React, { useState, useRef, useEffect, lazy, Suspense } from 'react';
import { Routes, Route } from 'react-router-dom';
import Navbar from './components/Navbar';
import Footer from './components/footer';
import ConnectModal from './components/ConnectModal';
import Toast from './components/Toast';
import ScrollToTop from './components/ScrollToTop';

// Landing page is eagerly imported for instant first-paint performance
import Home from './pages/Home';

// Secondary routes are code-split and loaded on demand
const Markets = lazy(() => import('./pages/Markets'));
const EarnPage = lazy(() => import('./pages/EarnPage'));
const ContactPage = lazy(() => import('./pages/ContactPage'));
const SupportPage = lazy(() => import('./pages/SupportPage'));
const FaqPage = lazy(() => import('./pages/FaqPage'));
const AboutPage = lazy(() => import('./pages/AboutPage'));
const LegalPage = lazy(() => import('./pages/LegalPage'));
const PrivacyPage = lazy(() => import('./pages/PrivacyPage'));
const TermsPage = lazy(() => import('./pages/TermsPage'));
const NotFoundPage = lazy(() => import('./pages/NotFoundPage'));

// Accessible loading fallback for code-split route transitions
const PageLoadingFallback = () => (
  <div
    role="status"
    aria-live="polite"
    className="min-h-[50vh] flex flex-col items-center justify-center p-8 text-gray-500 space-y-3"
  >
    <div
      className="w-8 h-8 border-3 border-blue-600/20 border-t-blue-600 rounded-full animate-spin"
      aria-hidden="true"
    />
    <span className="text-sm font-medium">Loading page...</span>
  </div>
);

function App() {
  const [isConnectOpen, setIsConnectOpen] = useState(false);
  const [connectedAccount, setConnectedAccount] = useState(null);
  const [toast, setToast] = useState(null);
  const toastTimerRef = useRef(null);

  // Clear pending toast timer on unmount to prevent memory leaks
  useEffect(() => {
    return () => {
      if (toastTimerRef.current) {
        clearTimeout(toastTimerRef.current);
      }
    };
  }, []);

  const showToast = (message, type = 'success') => {
    // Clear any active dismissal timer so older toasts cannot dismiss newer ones
    if (toastTimerRef.current) {
      clearTimeout(toastTimerRef.current);
    }
    setToast({ message, type });
    toastTimerRef.current = setTimeout(() => {
      setToast(null);
      toastTimerRef.current = null;
    }, 5000);
  };

  const handleCloseToast = () => {
    if (toastTimerRef.current) {
      clearTimeout(toastTimerRef.current);
      toastTimerRef.current = null;
    }
    setToast(null);
  };

  const handleConnectWallet = (account) => {
    setConnectedAccount(account);
    showToast(`Connected wallet: ${account.slice(0, 6)}...${account.slice(-4)}`, 'success');
  };

  const handleDisconnectWallet = () => {
    setConnectedAccount(null);
    showToast('Wallet disconnected successfully.', 'info');
  };

  return (
    <div className="min-h-screen flex flex-col bg-[#f5f8ff] text-gray-800">
      {/* Scroll restore on route transition */}
      <ScrollToTop />

      {/* Global Navigation Bar */}
      <Navbar
        onOpenConnectModal={() => setIsConnectOpen(true)}
        connectedAccount={connectedAccount}
      />

      {/* Main Routed Content */}
      <main className="flex-1">
        <Suspense fallback={<PageLoadingFallback />}>
          <Routes>
            <Route path="/" element={<Home onNotify={showToast} />} />
            <Route
              path="/markets"
              element={<Markets onOpenConnectModal={() => setIsConnectOpen(true)} />}
            />
            <Route
              path="/earn"
              element={
                <EarnPage
                  onNotify={showToast}
                  onOpenConnectModal={() => setIsConnectOpen(true)}
                />
              }
            />
            <Route path="/contact" element={<ContactPage onNotify={showToast} />} />
            <Route path="/support" element={<SupportPage />} />
            <Route path="/faq" element={<FaqPage />} />
            <Route path="/about" element={<AboutPage />} />
            <Route path="/legal" element={<LegalPage />} />
            <Route path="/privacy" element={<PrivacyPage />} />
            <Route path="/terms" element={<TermsPage />} />
            <Route path="*" element={<NotFoundPage />} />
          </Routes>
        </Suspense>
      </main>

      {/* Global Footer */}
      <Footer />

      {/* Web3 Browser Wallet Connect Modal */}
      <ConnectModal
        isOpen={isConnectOpen}
        onClose={() => setIsConnectOpen(false)}
        connectedAccount={connectedAccount}
        onConnect={handleConnectWallet}
        onDisconnect={handleDisconnectWallet}
      />

      {/* Notification Toast Feedback */}
      {toast && (
        <Toast
          message={toast.message}
          type={toast.type}
          onClose={handleCloseToast}
        />
      )}
    </div>
  );
}

export default App;
