import { type ComponentType, type ReactNode, useState } from "react";
import { Link, useSearchParams } from "react-router";

import { authService, sendConfirmationCode } from "#/api/auth";
import { authAnswer } from "#/lib/auth-errors";
import { MAIL_HINT } from "#/lib/auth-mail";
import { loadPage } from "#/lib/page-load";
import { authPath, landingUrl } from "#/lib/return-path";

import { AppleSignIn } from "./AppleSignIn";
import { AuthField, AuthForm, FormMistake, text } from "./AuthForm";
import { ConfirmAddress } from "./ConfirmAddress";

/** The password that the user typed twice. */
function newPassword(fields: FormData): string {
  const password = text(fields, "password");
  if (password !== text(fields, "confirmation")) {
    throw new FormMistake("The two passwords are different.");
  }
  return password;
}

/** The first field of a view. It takes the focus of a user who comes back. */
function EmailField({ autoFocus = false }: { autoFocus?: boolean }) {
  return (
    <AuthField
      label="Email"
      name="email"
      type="email"
      autoComplete="email"
      autoFocus={autoFocus}
    />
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
function leave(
  after: "signedIn" | "confirmed",
  redirectTo: string | null,
  signal: AbortSignal,
) {
  // The sign-in page can see the session first, and has then left already.
  if (!signal.aborted) loadPage(landingUrl(after, redirectTo));
}

interface Credentials {
  email: string;
  password: string;
}

/** Confirms the address of a user who gave the right password, and signs in. */
function ConfirmThenSignIn({
  credentials,
  onCancel,
}: {
  credentials: Credentials;
  onCancel: () => void;
}) {
  const [searchParams] = useSearchParams();
  const redirectTo = searchParams.get("redirectTo");
  return (
    <ConfirmAddress
      email={credentials.email}
      onCancel={onCancel}
      onConfirmed={async (signal) => {
        // The code is used up, so a failed sign-in goes on from the form.
        const after = await authService()
          .signIn.email({ ...credentials, fetchOptions: { signal } })
          .then(
            () => "signedIn" as const,
            () => "confirmed" as const,
          );
        leave(after, redirectTo, signal);
      }}
    />
  );
}

/**
 * Signs in with a password. When the address isn't confirmed, `step` takes the
 * place of the view. The service says so only after the right password, so no
 * code confirms an account that somebody else made with this address.
 */
function useSignIn() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [unconfirmed, setUnconfirmed] = useState<Credentials | null>(null);
  const [isBack, setIsBack] = useState(false);

  const signIn = async (credentials: Credentials, signal: AbortSignal) => {
    const redirectTo = searchParams.get("redirectTo");
    try {
      await authService().signIn.email({
        ...credentials,
        fetchOptions: { signal },
      });
    } catch (error) {
      if (authAnswer(error)?.code !== "EMAIL_NOT_VERIFIED") throw error;
      await sendConfirmationCode(credentials.email);
      // What the page says about the way here no longer counts.
      setSearchParams(redirectTo ? { redirectTo } : {}, { replace: true });
      setUnconfirmed(credentials);
      return;
    }
    leave("signedIn", redirectTo, signal);
  };

  const step = unconfirmed && (
    <ConfirmThenSignIn
      credentials={unconfirmed}
      onCancel={() => {
        setIsBack(true);
        setUnconfirmed(null);
      }}
    />
  );
  return { signIn, step, isBack };
}

function SignIn() {
  const { signIn, step, isBack } = useSignIn();

  if (step) return step;

  return (
    <>
      <AuthForm
        submitLabel="Sign in"
        onSubmit={async (fields, signal) => {
          await signIn(
            {
              email: text(fields, "email"),
              password: text(fields, "password"),
            },
            signal,
          );
          return undefined;
        }}
      >
        <EmailField autoFocus={isBack} />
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
  const { signIn, step, isBack } = useSignIn();

  if (step) return step;

  return (
    <>
      <AuthForm
        submitLabel="Create account"
        onSubmit={async (fields, signal) => {
          const credentials = {
            email: text(fields, "email"),
            password: newPassword(fields),
          };
          const { data } = await authService().signUp.email({
            name: text(fields, "name"),
            ...credentials,
            fetchOptions: { signal },
          });
          if (data?.token) {
            leave("signedIn", searchParams.get("redirectTo"), signal);
          } else {
            await signIn(credentials, signal);
          }
          return undefined;
        }}
      >
        <AuthField label="Name" name="name" autoComplete="name" />
        <EmailField autoFocus={isBack} />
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
          return `If ${email} has an account, a link to set a new password is on its way. It works for one hour. ${MAIL_HINT}`;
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
