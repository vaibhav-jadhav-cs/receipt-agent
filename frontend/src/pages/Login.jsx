import { useState } from "react";
import {
  confirmResetPassword,
  confirmSignUp,
  resendSignUpCode,
  resetPassword,
  signIn,
  signUp,
} from "aws-amplify/auth";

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
  );
}
