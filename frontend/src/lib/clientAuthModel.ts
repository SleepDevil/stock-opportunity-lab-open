export const CLIENT_AUTH_HEADER = 'X-Stock-Lab-CSRF';
export const CLIENT_AUTH_PATH = '/api/client-auth';

export function requiresClientAuth(path: string): boolean {
  const pathname = path.split('?', 1)[0];
  if (pathname === '/api/regulatory-alerts') {
    return Boolean(new URLSearchParams(path.split('?')[1] || '').get('user_email')?.trim());
  }
  return pathname === '/api/screen'
    || pathname === '/api/screen-reports'
    || pathname === '/api/screen-report'
    || pathname === '/api/screen-report/manual-push';
}

export function usesSyncApi(path: string): boolean {
  return path.startsWith('/api/notification-settings')
    || path.startsWith('/api/watchlist')
    || (path.split('?', 1)[0] === '/api/regulatory-alerts' && requiresClientAuth(path));
}
