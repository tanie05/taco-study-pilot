import { useState } from "react";
import tacoLogo from "../assets/taco.png";
import { login, signup } from "../services/api";

// Login / signup screen shown to anyone who isn't logged in — the rest of
// the app is unreachable until they authenticate.
export default function AuthPage({ onAuthenticated }) {
  const [mode, setMode] = useState("login"); // login | signup
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState(null);
  const [submitting, setSubmitting] = useState(false);

  const isSignup = mode === "signup";

  async function handleSubmit(event) {
    event.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const user = await (isSignup ? signup : login)(email, password);
      onAuthenticated(user);
    } catch (err) {
      setError(err.response?.data?.error ?? "Something went wrong. Please try again.");
      setSubmitting(false);
    }
  }

  function switchMode() {
    setMode(isSignup ? "login" : "signup");
    setError(null);
  }

  return (
    <div className="auth-page">
      <form className="auth-card" onSubmit={handleSubmit}>
        <div className="sidebar-logo">
          <img src={tacoLogo} alt="Taco Study Pilot" />
          taco study
        </div>
        <h2>{isSignup ? "Create your account" : "Welcome back"}</h2>

        <label>
          Email
          <input
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            autoComplete="email"
            required
            autoFocus
          />
        </label>
        <label>
          Password
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete={isSignup ? "new-password" : "current-password"}
            minLength={isSignup ? 8 : undefined}
            required
          />
        </label>
        {isSignup && <p className="muted auth-hint">At least 8 characters.</p>}

        {error && <p className="error">{error}</p>}

        <button type="submit" disabled={submitting}>
          {submitting ? "Please wait..." : isSignup ? "Sign up" : "Log in"}
        </button>

        <p className="muted auth-switch">
          {isSignup ? "Already have an account?" : "New here?"}{" "}
          <button type="button" className="link-button" onClick={switchMode}>
            {isSignup ? "Log in" : "Sign up"}
          </button>
        </p>
      </form>
    </div>
  );
}
