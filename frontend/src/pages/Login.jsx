import { useState } from "react";
import { confirmSignUp, resendSignUpCode, signIn, signUp } from "aws-amplify/auth";

export default function Login({ onAuthSuccess }) {
  const [mode, setMode] = useState("signin"); // "signin" | "signup" | "confirm"
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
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
