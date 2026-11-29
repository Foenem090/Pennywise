import React from 'react';
import { FaCheckCircle, FaExclamationCircle, FaInfoCircle, FaTimes } from 'react-icons/fa';
import { toSafeDisplayMessage } from '../utils/apiError';

const Toast = ({ message, type = 'success', onClose }) => {
  const safeMessage = toSafeDisplayMessage(message);
  if (!safeMessage) return null;

  const bgStyles = {
    success: 'bg-emerald-50 border-emerald-200 text-emerald-800',
    error: 'bg-rose-50 border-rose-200 text-rose-800',
    info: 'bg-blue-50 border-blue-200 text-blue-800',
  };

  const isError = type === 'error';

  const icons = {
    success: <FaCheckCircle className="text-emerald-500 shrink-0 text-lg" aria-hidden="true" />,
    error: <FaExclamationCircle className="text-rose-500 shrink-0 text-lg" aria-hidden="true" />,
    info: <FaInfoCircle className="text-blue-500 shrink-0 text-lg" aria-hidden="true" />,
  };

  return (
    <div className="fixed bottom-6 right-6 z-50 max-w-md w-[calc(100%-3rem)] animate-fade-in">
      <div
        role={isError ? 'alert' : 'status'}
        aria-live={isError ? 'assertive' : 'polite'}
        aria-atomic="true"
        className={`flex items-start justify-between p-4 rounded-xl border shadow-lg ${bgStyles[type] || bgStyles.info}`}
      >
        <div className="flex items-start space-x-3">
          <div className="pt-0.5">{icons[type] || icons.info}</div>
          <p className="text-sm font-medium leading-relaxed">{safeMessage}</p>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="ml-3 text-gray-400 hover:text-gray-600 transition-colors p-1 cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 rounded"
          aria-label="Close notification"
        >
          <FaTimes size={14} aria-hidden="true" />
        </button>
      </div>
    </div>
  );
};

export default Toast;

