import { useState } from "react";
import {
  confirmResetPassword,
  confirmSignUp,
  resendSignUpCode,
  resetPassword,
  signIn,
  signUp,
} from "aws-amplify/auth";
import Icon from "../components/Icon";
import Logo from "../components/Logo";

export default function Login({ onAuthSuccess }) {
  // "signin" | "signup" | "confirm" | "forgot_request" | "forgot_confirm"
  const [mode, setMode] = useState("signin");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");

  function switchMode(nextMode) {
    setMode(nextMode);
    setError("");
    setInfo("");
  }

  async function handleSignIn(event) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setInfo("");
    try {
      const result = await signIn({
        username: email.trim(),
        password,
      });
      if (result.nextStep?.signInStep === "CONFIRM_SIGN_UP") {
        setMode("confirm");
        setInfo("Please enter the verification code sent to your email.");
        return;
      }
      if (result.isSignedIn) {
        await onAuthSuccess();
      }
    } catch (err) {
      setError(err.message || "Sign in failed.");
    } finally {
      setBusy(false);
    }
  }

  async function handleSignUp(event) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setInfo("");
    try {
      const trimmedEmail = email.trim();
      const result = await signUp({
        username: trimmedEmail,
        password,
        options: {
          userAttributes: {
            email: trimmedEmail,
          },
        },
      });
      if (result.nextStep?.signUpStep === "CONFIRM_SIGN_UP") {
        setMode("confirm");
        setInfo("Account created! Check your email for the 6-digit verification code.");
      } else if (result.isSignUpComplete) {
        setMode("signin");
        setInfo("Account created! You can now sign in.");
      }
    } catch (err) {
      setError(err.message || "Sign up failed.");
    } finally {
      setBusy(false);
    }
  }

  async function handleConfirm(event) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setInfo("");
    try {
      await confirmSignUp({
        username: email.trim(),
        confirmationCode: code.trim(),
      });
      setMode("signin");
      setCode("");
      setInfo("Email confirmed! You can now sign in.");
    } catch (err) {
      setError(err.message || "Confirmation failed.");
    } finally {
      setBusy(false);
    }
  }

  async function handleResendCode() {
    if (!email.trim()) {
      setError("Enter your email address first.");
      return;
    }
    setBusy(true);
    setError("");
    setInfo("");
    try {
      await resendSignUpCode({ username: email.trim() });
      setInfo("A new verification code was sent to your email.");
    } catch (err) {
      setError(err.message || "Failed to resend verification code.");
    } finally {
      setBusy(false);
    }
  }

  async function handleRequestReset(event) {
    event.preventDefault();
    const trimmedEmail = email.trim();
    if (!trimmedEmail) {
      setError("Enter your email address first.");
      return;
    }
    setBusy(true);
    setError("");
    setInfo("");
    try {
      const output = await resetPassword({ username: trimmedEmail });
      const step = output?.nextStep?.resetPasswordStep;
      if (step === "CONFIRM_RESET_PASSWORD_WITH_CODE") {
        setMode("forgot_confirm");
        setCode("");
        setNewPassword("");
        setInfo("Check your email for the verification code, then enter a new password below.");
      } else if (step === "DONE") {
        setMode("signin");
        setInfo("Password reset complete. You can now sign in.");
      }
    } catch (err) {
      setError(err.message || "Could not start password reset.");
    } finally {
      setBusy(false);
    }
  }

  async function handleConfirmReset(event) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setInfo("");
    try {
      await confirmResetPassword({
        username: email.trim(),
        confirmationCode: code.trim(),
        newPassword,
      });
      setMode("signin");
      setCode("");
      setNewPassword("");
      setPassword("");
      setInfo("Password reset! You can now sign in with your new password.");
    } catch (err) {
      setError(err.message || "Password reset failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="auth-split">
      <section className="auth-brand-panel" aria-label="Receipt Agent overview">
        <div className="auth-brand-top">
          <Logo variant="sidebar" size={36} showTagline />
          <h1 className="auth-brand-headline">
            Turn messy bills into clean, audit-ready records.
          </h1>
          <ul className="auth-benefits">
            <li>
              <span className="auth-benefit-icon">
                <Icon name="upload" size={16} />
              </span>
              <span>Snap a bill</span>
            </li>
            <li>
              <span className="auth-benefit-icon">
                <Icon name="sparkle" size={16} />
              </span>
              <span>AI extracts and checks it</span>
            </li>
            <li>
              <span className="auth-benefit-icon">
                <Icon name="check" size={16} />
              </span>
              <span>You stay in control</span>
            </li>
          </ul>
        </div>

        <div className="auth-illustration" aria-hidden="true">
          <svg viewBox="0 0 320 140" fill="none" xmlns="http://www.w3.org/2000/svg">
            {/* Receipt card */}
            <path
              d="M24 20h84a6 6 0 0 1 6 6v94l-10-6-10 6-10-6-10 6-10-6-10 6-10-6-10 6-10-6V26a6 6 0 0 1 6-6z"
              fill="rgba(255,255,255,0.14)"
              stroke="rgba(255,255,255,0.3)"
              strokeWidth="1.5"
            />
            <rect x="38" y="38" width="44" height="6" rx="3" fill="rgba(255,255,255,0.8)" />
            <rect x="38" y="54" width="60" height="4" rx="2" fill="rgba(255,255,255,0.45)" />
            <rect x="38" y="66" width="52" height="4" rx="2" fill="rgba(255,255,255,0.45)" />
            <rect x="38" y="78" width="56" height="4" rx="2" fill="rgba(255,255,255,0.45)" />
            <rect x="38" y="96" width="38" height="6" rx="3" fill="#14B8A6" />

            {/* Arrow */}
            <path
              d="M132 70h34m-8-8l8 8-8 8"
              stroke="#A5B4FC"
              strokeWidth="2.2"
              strokeLinecap="round"
              strokeLinejoin="round"
            />

            {/* Structured data card */}
            <rect
              x="182"
              y="22"
              width="116"
              height="96"
              rx="12"
              fill="rgba(15,18,40,0.72)"
              stroke="rgba(165,180,252,0.45)"
              strokeWidth="1.5"
            />
            <rect x="196" y="36" width="22" height="22" rx="6" fill="#6366F1" />
            <rect x="226" y="38" width="56" height="6" rx="3" fill="#FFFFFF" opacity="0.9" />
            <rect x="226" y="49" width="36" height="4" rx="2" fill="#C7CBE0" opacity="0.7" />
            <rect x="196" y="72" width="44" height="10" rx="5" fill="rgba(20,184,166,0.22)" />
            <rect x="204" y="75" width="28" height="4" rx="2" fill="#2DD4BF" />
            <rect x="196" y="92" width="86" height="12" rx="6" fill="rgba(255,255,255,0.1)" />
            <rect x="204" y="96" width="48" height="4" rx="2" fill="#FFFFFF" opacity="0.85" />
          </svg>
        </div>
      </section>

      <div className="auth-form-panel">
        <div className="auth-card card">
          <div className="tab-row">
        <button
          type="button"
          className={`tab-btn ${mode === "signin" ? "tab-btn-active" : ""}`}
          onClick={() => switchMode("signin")}
        >
          Sign In
        </button>
        <button
          type="button"
          className={`tab-btn ${mode === "signup" ? "tab-btn-active" : ""}`}
          onClick={() => switchMode("signup")}
        >
          Sign Up
        </button>
        <button
          type="button"
          className={`tab-btn ${mode === "confirm" ? "tab-btn-active" : ""}`}
          onClick={() => switchMode("confirm")}
        >
          Confirm Email
        </button>
      </div>

      {error && <div className="alert alert-error">{error}</div>}
      {info && <div className="alert alert-info">{info}</div>}

      {mode === "signin" && (
        <form onSubmit={handleSignIn} className="form-stack">
          <label className="field">
            <span>Email</span>
            <input
              type="email"
              required
              autoComplete="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="you@example.com"
            />
          </label>
          <label className="field">
            <span>Password</span>
            <input
              type="password"
              required
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="••••••••"
            />
          </label>
          <button type="submit" className="btn btn-primary" disabled={busy}>
            {busy ? "Signing in..." : "Sign In"}
          </button>
          <div className="button-row" style={{ justifyContent: "flex-end" }}>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              disabled={busy}
              onClick={() => switchMode("forgot_request")}
            >
              Forgot password?
            </button>
          </div>
        </form>
      )}

      {mode === "forgot_request" && (
        <form onSubmit={handleRequestReset} className="form-stack">
          <h3 style={{ margin: "0 0 0.25rem" }}>Reset your password</h3>
          <p className="helper-text" style={{ marginTop: 0 }}>
            Enter your account email and we will send a Cognito verification code to reset your password.
          </p>
          <label className="field">
            <span>Email</span>
            <input
              type="email"
              required
              autoComplete="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="you@example.com"
            />
          </label>
          <div className="button-row">
            <button type="submit" className="btn btn-primary" disabled={busy}>
              {busy ? "Sending code..." : "Send Reset Code"}
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              disabled={busy}
              onClick={() => switchMode("signin")}
            >
              Back to Sign In
            </button>
          </div>
        </form>
      )}

      {mode === "forgot_confirm" && (
        <form onSubmit={handleConfirmReset} className="form-stack">
          <h3 style={{ margin: "0 0 0.25rem" }}>Set a new password</h3>
          <label className="field">
            <span>Email</span>
            <input
              type="email"
              required
              autoComplete="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="you@example.com"
            />
          </label>
          <label className="field">
            <span>Verification Code</span>
            <input
              type="text"
              required
              autoComplete="one-time-code"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              placeholder="123456"
            />
          </label>
          <label className="field">
            <span>New Password</span>
            <input
              type="password"
              required
              minLength={8}
              autoComplete="new-password"
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              placeholder="At least 8 chars, upper, lower, number"
            />
          </label>
          <p className="helper-text">
            Minimum 8 characters, including uppercase, lowercase, and a number.
          </p>
          <div className="button-row" style={{ flexWrap: "wrap" }}>
            <button type="submit" className="btn btn-primary" disabled={busy}>
              {busy ? "Resetting..." : "Reset Password"}
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              disabled={busy}
              onClick={handleRequestReset}
            >
              Resend Code
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              disabled={busy}
              onClick={() => switchMode("signin")}
            >
              Back to Sign In
            </button>
          </div>
        </form>
      )}

      {mode === "signup" && (
        <form onSubmit={handleSignUp} className="form-stack">
          <label className="field">
            <span>Email</span>
            <input
              type="email"
              required
              autoComplete="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="you@example.com"
            />
          </label>
          <label className="field">
            <span>Password</span>
            <input
              type="password"
              required
              minLength={8}
              autoComplete="new-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="At least 8 chars, upper, lower, number"
            />
          </label>
          <p className="helper-text">
            Minimum 8 characters, including uppercase, lowercase, and a number.
          </p>
          <button type="submit" className="btn btn-primary" disabled={busy}>
            {busy ? "Creating account..." : "Create Account"}
          </button>
        </form>
      )}

      {mode === "confirm" && (
        <form onSubmit={handleConfirm} className="form-stack">
          <label className="field">
            <span>Email</span>
            <input
              type="email"
              required
              autoComplete="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="you@example.com"
            />
          </label>
          <label className="field">
            <span>Verification Code</span>
            <input
              type="text"
              required
              value={code}
              onChange={(e) => setCode(e.target.value)}
              placeholder="123456"
            />
          </label>
          <div className="button-row">
            <button type="submit" className="btn btn-primary" disabled={busy}>
              {busy ? "Confirming..." : "Confirm Email"}
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              disabled={busy}
              onClick={handleResendCode}
            >
              Resend Code
            </button>
          </div>
        </form>
      )}
        </div>
      </div>
    </div>
  );
}
