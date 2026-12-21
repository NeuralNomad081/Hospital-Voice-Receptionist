'use client';

import { useEffect } from 'react';
import { useRouter } from 'next/navigation';
import { useSignedIn } from '@/lib/auth';

// Shows its children only to a signed-in owner; anyone else goes to the sign-in page.
// This is for the UI only: the backend checks the session token on every request.
export default function RequireSignIn({ children }) {
  const signedIn = useSignedIn();
  const router = useRouter();
  useEffect(() => {
    if (signedIn === false) router.replace('/');
  }, [signedIn, router]);
  return signedIn ? children : null;
}
