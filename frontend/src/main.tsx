import { StrictMode, useEffect, useState, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { Button, Center, Loader, MantineProvider, Paper, Stack, Text, Title, createTheme } from '@mantine/core';
import { Notifications } from '@mantine/notifications';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { RouterProvider } from '@tanstack/react-router';
import '@mantine/core/styles.css';
import '@mantine/dates/styles.css';
import '@mantine/notifications/styles.css';
import 'dayjs/locale/zh-cn';

import { router } from './App';
import { DesktopUpdateProvider } from './features/desktop/DesktopUpdate';
import { isDesktopRuntime, waitForDesktopBackend } from './lib/runtime';

const theme = createTheme({
  fontFamily: '"PingFang SC", "Microsoft YaHei", "Segoe UI", sans-serif',
  fontFamilyMonospace: '"SFMono-Regular", Consolas, monospace',
  primaryColor: 'cyan',
  primaryShade: { light: 8, dark: 3 },
  autoContrast: true,
  defaultRadius: 'md',
  cursorType: 'pointer',
  respectReducedMotion: true,
  colors: {
    cyan: ['#e6fffd', '#c5f7f3', '#9ff0ea', '#79e7e1', '#57ddd6', '#39cdc7', '#28b5b0', '#219590', '#187772', '#135a57'],
    dark: ['#f2f4f7', '#cbd1da', '#a0a8b6', '#737d8c', '#444c58', '#30353d', '#22262c', '#191c21', '#14171b', '#0f1114']
  },
  fontSizes: { xs: '12px', sm: '13px', md: '14px', lg: '16px', xl: '20px' },
  radius: { xs: '4px', sm: '6px', md: '10px', lg: '14px', xl: '18px' },
  spacing: { xs: '8px', sm: '12px', md: '16px', lg: '24px', xl: '32px' },
  headings: {
    fontFamily: '"PingFang SC", "Microsoft YaHei", "Segoe UI", sans-serif',
    fontWeight: '650',
    sizes: {
      h1: { fontSize: '28px', lineHeight: '1.35' },
      h2: { fontSize: '22px', lineHeight: '1.4' },
      h3: { fontSize: '18px', lineHeight: '1.45' }
    }
  },
  components: {
    Button: { defaultProps: { radius: 'sm', size: 'sm' } },
    ActionIcon: { defaultProps: { radius: 'sm' } },
    Badge: { defaultProps: { radius: 'sm', fw: 600 } },
    Input: { defaultProps: { radius: 'sm' } },
    Tabs: { defaultProps: { color: 'cyan' } },
    Table: { defaultProps: { highlightOnHover: true } },
    Tooltip: { defaultProps: { radius: 'sm', withArrow: true } },
    Alert: { defaultProps: { radius: 'md' } }
  }
});

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 60_000,
      refetchOnWindowFocus: false
    }
  }
});

function DesktopBootstrap({ children }: { children: ReactNode }) {
  const desktop = isDesktopRuntime();
  const [attempt, setAttempt] = useState(0);
  const [status, setStatus] = useState<'checking' | 'ready' | 'error'>(desktop ? 'checking' : 'ready');
  const [message, setMessage] = useState('正在连接行情与策略服务...');

  useEffect(() => {
    if (!desktop) {
      return;
    }
    let active = true;
    setStatus('checking');
    setMessage('正在连接行情与策略服务...');
    void waitForDesktopBackend()
      .then(() => {
        if (active) {
          setStatus('ready');
        }
      })
      .catch((error: unknown) => {
        if (active) {
          setMessage(error instanceof Error ? error.message : String(error));
          setStatus('error');
        }
      });
    return () => {
      active = false;
    };
  }, [attempt, desktop]);

  if (status === 'ready') {
    return children;
  }

  return (
    <Center mih="100vh" p="xl" bg="gray.0">
      <Paper withBorder radius="md" p="xl" maw={520} w="100%">
        <Stack gap="md" align="flex-start">
          {status === 'checking' ? <Loader size="sm" /> : null}
          <Title order={2} size="h3">Stock Opportunity Lab</Title>
          <Text c="dimmed">{message}</Text>
          {status === 'error' ? (
            <Button onClick={() => setAttempt((value) => value + 1)}>重新连接</Button>
          ) : null}
        </Stack>
      </Paper>
    </Center>
  );
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <MantineProvider defaultColorScheme="dark" theme={theme}>
        <Notifications position="top-right" />
        <DesktopUpdateProvider>
          <DesktopBootstrap>
            <RouterProvider router={router} />
          </DesktopBootstrap>
        </DesktopUpdateProvider>
      </MantineProvider>
    </QueryClientProvider>
  </StrictMode>
);
