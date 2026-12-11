import { useRef, useState } from 'react';
import { ApiError, loginUser, registerUser } from '../api/client';

const MIN_PASSWORD_LENGTH = 8;

export default function AuthPanel({ onAuthSuccess, notice = '' }) {
  const [mode, setMode] = useState('login');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState('');

  // Synchronous in-flight guard prevents duplicate submissions on rapid clicks
  const submitInFlightRef = useRef(false);

  const isRegister = mode === 'register';

  const handleModeChange = (nextMode) => {
    if (isSubmitting || mode === nextMode) return;
    setMode(nextMode);
    setError('');
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (submitInFlightRef.current) return;

    const trimmedUsername = username.trim();
    if (!trimmedUsername) {
      setError('Please enter a username.');
      return;
    }
    if (!password) {
      setError('Please enter a password.');
      return;
    }
    if (isRegister && password.length < MIN_PASSWORD_LENGTH) {
      setError(
        `Password must be at least ${MIN_PASSWORD_LENGTH} characters long.`
      );
      return;
    }

    submitInFlightRef.current = true;
    setIsSubmitting(true);
    setError('');

    try {
      const payload = isRegister
        ? await registerUser(trimmedUsername, password)
        : await loginUser(trimmedUsername, password);
      setPassword('');
      setShowPassword(false);
      onAuthSuccess(payload);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : 'Unable to complete authentication. Please try again.'
      );
    } finally {
      setIsSubmitting(false);
      submitInFlightRef.current = false;
    }
  };

  const displayError = error || notice;

  return (
    <section className="panel auth-panel" aria-label="Account authentication">
      <div className="auth-header">
        <div className="auth-icon-badge" aria-hidden="true">
          <svg
            width="22"
            height="22"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
          >
            <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
            <path d="M9 12l2 2 4-4" />
          </svg>
        </div>
        <h2>{isRegister ? 'Create Account' : 'Welcome Back'}</h2>
        <p className="auth-subtitle">
          {isRegister
            ? 'Create an account to save, reopen, and manage your dataset sessions.'
            : 'Sign in to upload datasets, reopen saved sessions, and run grounded analysis.'}
        </p>
      </div>

      <div
        className="sidebar-tabs auth-tabs"
        role="tablist"
        aria-label="Authentication mode"
      >
        <button
          type="button"
          role="tab"
          aria-selected={!isRegister}
          className={`sidebar-tab ${!isRegister ? 'sidebar-tab--active' : ''}`}
          onClick={() => handleModeChange('login')}
          disabled={isSubmitting}
        >
          Sign In
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={isRegister}
          className={`sidebar-tab ${isRegister ? 'sidebar-tab--active' : ''}`}
          onClick={() => handleModeChange('register')}
          disabled={isSubmitting}
        >
          Create Account
        </button>
      </div>

      {displayError && (
        <div className="alert alert--error auth-alert" role="alert">
          {displayError}
        </div>
      )}

      <form className="auth-form" onSubmit={handleSubmit} noValidate>
        <label className="form-field">
          <span className="form-label">Username</span>
          <input
            type="text"
            className="form-control"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            placeholder="Enter your username"
            autoComplete="username"
            disabled={isSubmitting}
            required
          />
        </label>

        <div className="form-field">
          <label className="form-label" htmlFor="auth-password-input">
            Password
          </label>
          <div className="password-input-wrap">
            <input
              id="auth-password-input"
              type={showPassword ? 'text' : 'password'}
              className="form-control password-control"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder={
                isRegister
                  ? `At least ${MIN_PASSWORD_LENGTH} characters`
                  : 'Enter your password'
              }
              autoComplete={isRegister ? 'new-password' : 'current-password'}
              disabled={isSubmitting}
              required
            />
            <button
              type="button"
              className="password-toggle"
              onClick={() => setShowPassword((prev) => !prev)}
              aria-label={showPassword ? 'Hide password' : 'Show password'}
              aria-pressed={showPassword}
              disabled={isSubmitting}
            >
              {showPassword ? (
                <svg
                  width="18"
                  height="18"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94" />
                  <path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19" />
                  <line x1="1" y1="1" x2="23" y2="23" />
                </svg>
              ) : (
                <svg
                  width="18"
                  height="18"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z" />
                  <circle cx="12" cy="12" r="3" />
                </svg>
              )}
            </button>
          </div>
          <span className="form-hint">
            {isRegister
              ? `Minimum ${MIN_PASSWORD_LENGTH} characters. Your session token is kept strictly in memory.`
              : 'Minimum 8 characters for new accounts. Tokens are kept strictly in memory.'}
          </span>
        </div>

        <button
          type="submit"
          className="btn btn--primary auth-submit"
          disabled={isSubmitting}
        >
          {isSubmitting
            ? isRegister
              ? 'Creating Account...'
              : 'Signing In...'
            : isRegister
            ? 'Create Account'
            : 'Sign In'}
        </button>
      </form>
    </section>
  );
}
