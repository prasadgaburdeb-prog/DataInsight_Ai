import { useRef, useState } from 'react';
import { ApiError, loginUser, registerUser } from '../api/client';

const MIN_PASSWORD_LENGTH = 8;

export default function AuthPanel({ onAuthSuccess, notice = '' }) {
  const [mode, setMode] = useState('login');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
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
        <h2>{isRegister ? 'Create Account' : 'Sign In'}</h2>
        <p className="auth-subtitle">
          {isRegister
            ? 'Create an account to save, reopen, and manage your dataset sessions.'
            : 'Sign in to upload datasets, reopen saved sessions, and run grounded analysis.'}
        </p>
      </div>

      <div className="sidebar-tabs auth-tabs" role="tablist" aria-label="Authentication mode">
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

        <label className="form-field">
          <span className="form-label">Password</span>
          <input
            type="password"
            className="form-control"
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
          <span className="form-hint">
            {isRegister
              ? `Minimum ${MIN_PASSWORD_LENGTH} characters. Your session token is kept strictly in memory.`
              : 'Minimum 8 characters for new accounts. Tokens are kept strictly in memory.'}
          </span>
        </label>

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
