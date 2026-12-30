import { useState } from "react";
import { Link } from "react-router-dom";
import { asset } from "../design.js";

/**
 * THE SIGN-IN SCREEN: a photograph on the left, the form on the right.
 * Shared by the golfer log-in and the operator console sign-in so the two
 * look like one product. Children are the form fields and button.
 */
export default function AuthSplit({ image = "marsh", eyebrow, title, subtitle,
                                    onSubmit, error, children, footer }) {
  return (
    <div className="tv-auth"
         style={{ "--auth-img": `url(${asset(`tv/photo-${image}.webp`)})`,
                  "--auth-img-sm": `url(${asset(`tv/photo-${image}-960.webp`)})` }}>
      <div className="tv-auth-photo">
        <Link to="/" aria-label="TeeVision home">
          <img src={asset("tv/teevision-wordmark-ivory.png")} alt="TeeVision"
               width="1200" height="376" />
        </Link>
      </div>
      <main className="tv-auth-panel">
        <form className="tv-auth-form" onSubmit={onSubmit}>
          <p className="tv-auth-eyebrow">{eyebrow}</p>
          <h1>{title}</h1>
          {subtitle && <p className="tv-auth-sub">{subtitle}</p>}
          {children}
          {error && <p className="err-text" role="alert">{error}</p>}
          {footer}
        </form>
      </main>
    </div>
  );
}

/** A labelled field; password fields get a show/hide eye. */
export function AuthField({ label, type = "text", hint, ...rest }) {
  const [show, setShow] = useState(false);
  const isPw = type === "password";
  return (
    <label className="tv-auth-field">
      <span>{label}</span>
      <div className="tv-auth-input">
        <input type={isPw && show ? "text" : type} {...rest} />
        {isPw && (
          <button type="button" className="tv-auth-eye"
                  aria-label={show ? "Hide password" : "Show password"}
                  onClick={() => setShow((v) => !v)}>
            <svg viewBox="0 0 24 24" width="22" height="22" fill="none"
                 stroke="currentColor" strokeWidth="1.6" strokeLinecap="round"
                 strokeLinejoin="round" aria-hidden="true">
              <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z" />
              <circle cx="12" cy="12" r="3" />
              {show && <path d="M4 4l16 16" />}
            </svg>
          </button>
        )}
      </div>
      {hint && <small className="tv-auth-hint">{hint}</small>}
    </label>
  );
}

/** A labelled drop-down in the same style as the text fields. */
export function AuthSelect({ label, children, ...rest }) {
  return (
    <label className="tv-auth-field">
      <span>{label}</span>
      <div className="tv-auth-input">
        <select {...rest}>{children}</select>
      </div>
    </label>
  );
}
