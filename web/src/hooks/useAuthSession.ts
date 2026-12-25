import { authClient } from "#/api/auth";

const SIGNED_OUT = { data: null, isPending: false, error: null };

/** The signed-in user's session. Always empty in a build without sign-in. */
export const useAuthSession = authClient?.useSession ?? (() => SIGNED_OUT);
