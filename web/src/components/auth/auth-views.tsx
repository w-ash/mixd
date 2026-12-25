import type { ComponentType, ReactNode } from "react";
import { Link, useSearchParams } from "react-router";

import { authService } from "#/api/auth";
import { authAnswer } from "#/lib/auth-errors";
import { loadPage } from "#/lib/page-load";
import { authPath, landingUrl } from "#/lib/return-path";

import { AppleSignIn } from "./AppleSignIn";
import { AuthField, AuthForm, FormMistake } from "./AuthForm";

const text = (fields: FormData, name: string) => String(fields.get(name));

/** The password that the user typed twice. */
function newPassword(fields: FormData): string {
  const password = text(fields, "password");
  if (password !== text(fields, "confirmation")) {
    throw new FormMistake("The two passwords are different.");
  }
  return password;
}

function EmailField() {
  return (
    <AuthField label="Email" name="email" type="email" autoComplete="email" />
  );
}

function NewPasswordFields({ label }: { label: string }) {
  const rules = {
    type: "password",
    autoComplete: "new-password",
    minLength: 8,
    maxLength: 128,
  };
  return (
    <>
      <AuthField label={label} name="password" {...rules} />
      <AuthField label="Confirm password" name="confirmation" {...rules} />
    </>
  );
}

/** A link to another view. It keeps the page to open after sign-in. */
function ViewLink({ view, children }: { view: string; children: ReactNode }) {
  const [searchParams] = useSearchParams();
  return (
    <Link
      to={authPath(view, searchParams.get("redirectTo"))}
      className="font-display text-sm text-primary hover:underline"
    >
      {children}
    </Link>
  );
}

/**
 * Leaves the sign-in views with a page load. The session in memory can still be
 * empty after a sign-in, and nothing reads it again.
 */
function leave(redirectTo: string | null) {
  // The sign-in page can see the session first, and has then left already.
  if (window.location.pathname.startsWith("/auth/")) {
    loadPage(landingUrl("signedIn", redirectTo));
  }
}

function SignIn() {
  const [searchParams, setSearchParams] = useSearchParams();
  return (
    <>
      <AuthForm
        submitLabel="Sign in"
        onSubmit={async (fields) => {
          const redirectTo = searchParams.get("redirectTo");
          const email = text(fields, "email");
          try {
            await authService().signIn.email({
              email,
              password: text(fields, "password"),
            });
          } catch (error) {
            if (authAnswer(error)?.code !== "EMAIL_NOT_VERIFIED") throw error;
            await authService().sendVerificationEmail({
              email,
              callbackURL: landingUrl("confirmed", redirectTo),
            });
            // What the page says about an older link no longer counts.
            setSearchParams(redirectTo ? { redirectTo } : {}, {
              replace: true,
            });
            return `Your address isn't confirmed yet. Open the link in the email we just sent to ${email}, then sign in.`;
          }
          leave(redirectTo);
          return undefined;
        }}
      >
        <EmailField />
        <AuthField
          label="Password"
          name="password"
          type="password"
          autoComplete="current-password"
          aside={<ViewLink view="forgot-password">Forgot password?</ViewLink>}
        />
      </AuthForm>
      <AppleSignIn />
      <p className="text-center text-sm text-text-muted">
        New here? <ViewLink view="sign-up">Create an account</ViewLink>
      </p>
    </>
  );
}

function SignUp() {
  const [searchParams] = useSearchParams();
  return (
    <>
      <AuthForm
        submitLabel="Create account"
        onSubmit={async (fields) => {
          const redirectTo = searchParams.get("redirectTo");
          const email = text(fields, "email");
          const { data } = await authService().signUp.email({
            name: text(fields, "name"),
            email,
            password: newPassword(fields),
            callbackURL: landingUrl("confirmed", redirectTo),
          });
          if (!data?.token) {
            return `Almost there: open the link in the email we sent to ${email}, then sign in.`;
          }
          leave(redirectTo);
          return undefined;
        }}
      >
        <AuthField label="Name" name="name" autoComplete="name" />
        <EmailField />
        <NewPasswordFields label="Password" />
      </AuthForm>
      <AppleSignIn />
      <p className="text-center text-sm text-text-muted">
        Have an account? <ViewLink view="sign-in">Sign in</ViewLink>
      </p>
    </>
  );
}

function ForgotPassword() {
  return (
    <>
      <AuthForm
        submitLabel="Email me a link"
        onSubmit={async (fields) => {
          const email = text(fields, "email");
          await authService().requestPasswordReset({
            email,
            redirectTo: `${window.location.origin}/auth/reset-password`,
          });
          return `If ${email} has an account, a link to set a new password is on its way. It works for one hour.`;
        }}
      >
        <EmailField />
      </AuthForm>
      <p className="text-center">
        <ViewLink view="sign-in">Back to sign-in</ViewLink>
      </p>
    </>
  );
}

function ResetPassword() {
  const [searchParams, setSearchParams] = useSearchParams();
  const token = searchParams.get("token");

  if (!token) {
    return (
      <div className="space-y-4 text-center">
        <p role="alert" className="text-sm text-text">
          This link no longer works.
        </p>
        <ViewLink view="forgot-password">Send me a new one</ViewLink>
      </div>
    );
  }

  return (
    <>
      <AuthForm
        submitLabel="Save password"
        onSubmit={async (fields) => {
          try {
            await authService().resetPassword({
              newPassword: newPassword(fields),
              token,
            });
          } catch (error) {
            if (authAnswer(error)?.code !== "INVALID_TOKEN") throw error;
            // The token has expired since the link was opened.
            setSearchParams({}, { replace: true });
            return undefined;
          }
          return "Your new password is saved.";
        }}
      >
        <NewPasswordFields label="New password" />
      </AuthForm>
      <p className="text-center">
        <ViewLink view="sign-in">Go to sign-in</ViewLink>
      </p>
    </>
  );
}

interface AuthViewSpec {
  lead: string;
  View: ComponentType;
}

/** The sign-in views, by the last part of their address. */
export const AUTH_VIEWS: Readonly<Record<string, AuthViewSpec>> = {
  "sign-in": { lead: "Sign in to continue", View: SignIn },
  "sign-up": { lead: "Create an account to get started", View: SignUp },
  "forgot-password": {
    lead: "We'll send you a link to set a new password",
    View: ForgotPassword,
  },
  "reset-password": { lead: "Choose a new password", View: ResetPassword },
};
