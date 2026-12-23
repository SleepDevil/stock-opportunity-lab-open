import { useEffect, useState } from 'react';
import { Alert, Badge, Button, Checkbox, Group, Paper, SimpleGrid, Stack, Switch, Text, TextInput, ThemeIcon } from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';
import { Bot, CloudOff, Link2, Mail, MessageSquareText, RefreshCw, Send, Settings2 } from 'lucide-react';

import { ConfigPanel } from '../../components/ConfigPanel';
import {
  fetchNotificationSettings,
  saveNotificationSettings,
  sendTestNotification
} from '../../lib/api';
import { isDesktopRuntime } from '../../lib/runtime';
import type { AppConfig, NotificationSettings } from '../../types/api';
import {
  normalizeDesktopWatchlist
} from '../desktop/desktopWidgetModel';
import { generateWebWatchlistCommentary } from '../watchlist/watchlistCommentary';
import { useWatchlistSync } from '../watchlist/useWatchlistSync';
import { WatchlistCommentaryPreview } from '../watchlist/WatchlistCommentaryPreview';
import { WebWatchlistEditor } from '../watchlist/WebWatchlistEditor';
import {
  boardOptions,
  defaultScreenPreferences,
  isValidEmailInput,
  normalizeEmailInput,
  presetMainBoardOnly,
  sanitizeBoards,
  type ScreenPreferences
} from './settingsModel';

type SettingsPageProps = {
  screenPreferences: ScreenPreferences;
  setScreenPreferences: (value: ScreenPreferences) => void;
  userEmail: string;
  setUserEmail: (value: string) => void;
  config?: AppConfig;
  configLoading: boolean;
};

export function SettingsPage({
  screenPreferences,
  setScreenPreferences,
  userEmail,
  setUserEmail,
  config,
  configLoading
}: SettingsPageProps) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const desktopRuntime = isDesktopRuntime();
  const [notificationEmail, setNotificationEmail] = useState(normalizeEmailInput(userEmail));
  const [watchlistFeishuEnabled, setWatchlistFeishuEnabled] = useState(false);
  const [watchlistFeishuChatId, setWatchlistFeishuChatId] = useState('');
  const [watchlistPlatformUrl, setWatchlistPlatformUrl] = useState('');
  const savedAccountEmail = normalizeEmailInput(userEmail);
  const normalizedNotificationEmail = normalizeEmailInput(notificationEmail);
  const notificationEmailValid = isValidEmailInput(normalizedNotificationEmail);
  const effectiveNotificationEmail = isValidEmailInput(userEmail || notificationEmail)
    ? normalizeEmailInput(userEmail || notificationEmail)
    : '';
  const watchlistSync = useWatchlistSync(savedAccountEmail);
  const watchlist = watchlistSync.watchlist;
  const notificationQuery = useQuery({
    queryKey: ['notification-settings', userEmail],
    queryFn: () => fetchNotificationSettings(userEmail || undefined)
  });
  const saveNotificationMutation = useMutation({
    mutationFn: saveNotificationSettings,
    onSuccess: (result) => {
      const savedEmail = result.user_email ?? '';
      setNotificationEmail(normalizeEmailInput(savedEmail));
      setUserEmail(savedEmail);
      setScreenPreferences({
        boardExclusionEnabled: Boolean(result.board_exclusion_enabled),
        excludedBoards: sanitizeBoards(result.excluded_boards)
      });
      queryClient.setQueryData(['notification-settings', savedEmail], result);
      notifications.show({
        color: 'teal',
        title: '设置已保存',
        message: result.watchlist_commentary_feishu_enabled
          ? `自选锐评会推送到群 ${result.watchlist_commentary_feishu_chat_id}。`
          : `后续任务会按 ${result.user_email} 的偏好运行。`
      });
    },
    onError: (error) => {
      notifications.show({
        color: 'red',
        title: '账户设置保存失败',
        message: error instanceof Error ? error.message : '请检查邮箱格式'
      });
    }
  });
  const testNotificationMutation = useMutation({
    mutationFn: sendTestNotification,
    onSuccess: (result) => {
      notifications.show({
        color: result.ok ? 'teal' : 'orange',
        title: result.ok ? '测试通知已发送' : '测试通知未发送',
        message: result.message
      });
    },
    onError: (error) => {
      notifications.show({
        color: 'red',
        title: '测试通知失败',
        message: error instanceof Error ? error.message : '通知接口返回异常'
      });
    }
  });
  const saveWatchlistSubscriptionMutation = useMutation({
    mutationFn: async () => {
      const settings = await saveNotificationSettings(notificationSettingsPayload());
      const email = normalizeEmailInput(settings.user_email ?? notificationEmail);
      if (!email) {
        throw new Error('请先填写邮箱作为登录标识');
      }
      return settings;
    },
    onSuccess: (settings) => {
      const savedEmail = settings.user_email ?? '';
      setNotificationEmail(normalizeEmailInput(savedEmail));
      setUserEmail(savedEmail);
      setScreenPreferences({
        boardExclusionEnabled: Boolean(settings.board_exclusion_enabled),
        excludedBoards: sanitizeBoards(settings.excluded_boards)
      });
      queryClient.setQueryData(['notification-settings', savedEmail], settings);
      notifications.show({
        color: 'teal',
        title: '群订阅配置已保存',
        message: watchlistFeishuEnabled
          ? watchlistSync.status === 'synced'
            ? `服务端定时器会按已同步的 ${watchlist.length} 只自选推送到群聊。`
            : '订阅配置已保存；自选仍保留在本地，网络恢复后请点击重试同步。'
          : '自选名单保持自动同步，群推送已关闭。'
      });
    },
    onError: (error) => {
      notifications.show({
        color: 'red',
        title: '自选订阅保存失败',
        message: error instanceof Error ? error.message : '请检查自选名单、邮箱与群订阅配置'
      });
    }
  });
  const manualWatchlistNotificationMutation = useMutation({
    mutationFn: (email: string) => generateWebWatchlistCommentary({
      watchlist,
      userEmail: email,
      manual: true
    }),
    onSuccess: (result) => {
      notifications.show({
        color: result.delivery.status === 'sent' ? 'teal' : 'orange',
        title: result.delivery.status === 'sent' ? '真实自选锐评已发送' : '锐评已生成，但未推送',
        message: `${result.title} · ${result.delivery.message}`
      });
    },
    onError: (error) => {
      notifications.show({
        color: 'red',
        title: '真实锐评发送失败',
        message: error instanceof Error ? error.message : '请检查自选行情、订阅配置与机器人权限'
      });
    }
  });
  const activeLabels = boardOptions.filter((item) => screenPreferences.excludedBoards.includes(item.value)).map((item) => item.label);
  const requestPreview = screenPreferences.boardExclusionEnabled ? screenPreferences.excludedBoards : [];
  const aiModelLabel = '行情规则代笔';
  const savedWatchlistConfigMatches = Boolean(
    notificationQuery.data?.user_email === effectiveNotificationEmail
    && Boolean(notificationQuery.data.watchlist_commentary_feishu_enabled) === watchlistFeishuEnabled
    && (notificationQuery.data.watchlist_commentary_feishu_chat_id ?? '') === watchlistFeishuChatId.trim()
    && (notificationQuery.data.watchlist_commentary_platform_url ?? '') === watchlistPlatformUrl.trim()
  );
  const serverWatchlistKey = normalizeDesktopWatchlist(watchlistSync.serverWatchlist?.stocks ?? [])
    .map((stock) => `${stock.code}:${stock.name}`)
    .join('|');
  const currentWatchlistKey = normalizeDesktopWatchlist(watchlist)
    .map((stock) => `${stock.code}:${stock.name}`)
    .join('|');
  const savedWatchlistMatches = Boolean(
    watchlistSync.status === 'synced'
    && watchlistSync.serverWatchlist
    && watchlistSync.serverWatchlist.user_email === effectiveNotificationEmail
    && serverWatchlistKey === currentWatchlistKey
  );

  useEffect(() => {
    if (!userEmail) {
      return;
    }
    setNotificationEmail(normalizeEmailInput(userEmail));
  }, [userEmail]);

  useEffect(() => {
    const data = notificationQuery.data;
    if (!data) {
      return;
    }
    setWatchlistFeishuEnabled(Boolean(data.watchlist_commentary_feishu_enabled));
    setWatchlistFeishuChatId(data.watchlist_commentary_feishu_chat_id ?? '');
    setWatchlistPlatformUrl(data.watchlist_commentary_platform_url ?? '');
    if (!data.user_email) return;
    setNotificationEmail(normalizeEmailInput(data.user_email));
    setScreenPreferences({
      boardExclusionEnabled: Boolean(data.board_exclusion_enabled),
      excludedBoards: sanitizeBoards(data.excluded_boards)
    });
  }, [notificationQuery.data, setScreenPreferences]);

  function update(patch: Partial<ScreenPreferences>) {
    setScreenPreferences({
      ...screenPreferences,
      ...patch,
      excludedBoards: patch.excludedBoards ? sanitizeBoards(patch.excludedBoards) : screenPreferences.excludedBoards
    });
  }

  function notificationSettingsPayload(): NotificationSettings {
    return {
      user_email: normalizeEmailInput(notificationEmail),
      board_exclusion_enabled: screenPreferences.boardExclusionEnabled,
      excluded_boards: requestPreview,
      watchlist_commentary_feishu_enabled: watchlistFeishuEnabled,
      watchlist_commentary_feishu_chat_id: watchlistFeishuChatId.trim() || null,
      watchlist_commentary_platform_url: watchlistPlatformUrl.trim() || null
    };
  }

  return (
    <Stack className="settings-page" gap="md">
      <nav className="settings-section-nav" aria-label="设置分区">
        <a href="#settings-boards">板块规则</a>
        <a href="#settings-active">生效状态</a>
        <a href="#settings-account">账户与通知</a>
        {!desktopRuntime ? <a href="#settings-watchlist">自选与群订阅</a> : null}
        <a href="#settings-parameters">策略参数</a>
      </nav>
      <SimpleGrid cols={{ base: 1, lg: 2 }} spacing="md">
        <Paper component="section" id="settings-boards" tabIndex={-1} className="settings-card" withBorder>
          <Group justify="space-between" align="flex-start" mb="md">
            <div>
              <Text fw={650}>账户权限过滤</Text>
              <Text size="sm" c="dimmed">控制扫描和回放时是否排除暂时不可交易的市场板块。</Text>
            </div>
            <Badge color={screenPreferences.boardExclusionEnabled ? 'teal' : 'gray'} variant="light">
              {screenPreferences.boardExclusionEnabled ? '已启用' : '已关闭'}
            </Badge>
          </Group>

          <Switch
            label="启用板块排除"
            checked={screenPreferences.boardExclusionEnabled}
            onChange={(event) => update({ boardExclusionEnabled: event.currentTarget.checked })}
          />

          <Checkbox.Group
            mt="md"
            label="排除范围"
            description="双创由创业板和科创板组成；北交所单独控制。"
            value={screenPreferences.excludedBoards}
            onChange={(values) => update({ excludedBoards: values })}
          >
            <Stack gap="xs" mt="xs">
              {boardOptions.map((item) => (
                <div className={screenPreferences.boardExclusionEnabled ? 'board-option-card' : 'board-option-card disabled'} key={item.value}>
                  <Checkbox value={item.value} label={item.label} disabled={!screenPreferences.boardExclusionEnabled} />
                  <span>{item.detail}</span>
                </div>
              ))}
            </Stack>
          </Checkbox.Group>

          <Group gap="xs" mt="md">
            <Button size="xs" variant="light" color="teal" onClick={() => setScreenPreferences(presetMainBoardOnly)}>
              排除双创+北交所
            </Button>
            <Button size="xs" variant="light" color="blue" onClick={() => setScreenPreferences({ boardExclusionEnabled: true, excludedBoards: ['bse'] })}>
              只排除北交所
            </Button>
            <Button size="xs" variant="subtle" color="dark" onClick={() => setScreenPreferences(defaultScreenPreferences)}>
              清空排除
            </Button>
          </Group>
        </Paper>

        <Paper component="section" id="settings-active" tabIndex={-1} className="settings-card" withBorder>
          <Group justify="space-between" align="flex-start" mb="md">
            <div>
              <Text fw={650}>当前生效状态</Text>
              <Text size="sm" c="dimmed">扫描、策略回放与交易明细共用这些板块设置。</Text>
            </div>
            <Button size="xs" color="dark" variant="filled" onClick={() => navigate({ to: '/' })}>
              回到扫描
            </Button>
          </Group>

          <div className="settings-preview">
            <span>板块过滤</span>
            <strong>{screenPreferences.boardExclusionEnabled ? (activeLabels.join(' / ') || '未选择板块') : '关闭'}</strong>
          </div>
          <div className="settings-preview">
            <span>报告影响</span>
            <strong>{screenPreferences.boardExclusionEnabled ? '新扫描和历史回放均排除所选板块' : '不做板块排除'}</strong>
          </div>
        </Paper>
      </SimpleGrid>

      <Paper component="section" id="settings-account" tabIndex={-1} className="settings-card" withBorder>
        <Group justify="space-between" align="flex-start" mb="md">
          <div>
            <Text fw={650}>同步账户与通知</Text>
            <Text size="sm" c="dimmed">完整邮箱是 Web、客户端和 FaaS 共用的同步标识，也用于后台任务完成后的飞书通知。</Text>
          </div>
          <Badge color={userEmail ? 'teal' : 'gray'} variant="light">
            {userEmail ? '已绑定' : '未绑定'}
          </Badge>
        </Group>
        <SimpleGrid cols={{ base: 1, md: 2 }} spacing="sm">
          <TextInput
            label="同步账户邮箱"
            placeholder="name@example.com"
            value={notificationEmail}
            leftSection={<Mail size={15} />}
            disabled={notificationQuery.isLoading}
            error={notificationEmail && !notificationEmailValid ? '请输入包含域名的完整邮箱' : undefined}
            onChange={(event) => setNotificationEmail(event.currentTarget.value)}
          />
          <div className="notification-actions">
            <Button
              color="dark"
              variant="filled"
              leftSection={<Settings2 size={16} />}
              loading={saveNotificationMutation.isPending}
              disabled={notificationQuery.isLoading || !notificationEmailValid}
              onClick={() => saveNotificationMutation.mutate(notificationSettingsPayload())}
            >
              {savedAccountEmail ? '保存账户设置' : '绑定并保存账户'}
            </Button>
            <Button
              variant="light"
              color="teal"
              leftSection={<Send size={16} />}
              loading={testNotificationMutation.isPending}
              disabled={!effectiveNotificationEmail}
              onClick={() => testNotificationMutation.mutate(effectiveNotificationEmail)}
            >
              发送测试
            </Button>
          </div>
        </SimpleGrid>
      </Paper>

      {!desktopRuntime ? (
      <Paper component="section" id="settings-watchlist" tabIndex={-1} className="settings-card watchlist-feishu-settings" withBorder>
        <Group justify="space-between" align="flex-start" mb="md">
          <Group gap="sm" align="flex-start" wrap="nowrap">
            <ThemeIcon color="teal" variant="light" size="lg"><Bot size={19} /></ThemeIcon>
            <div>
              <Text fw={650}>行情与选股群订阅</Text>
              <Text size="sm" c="dimmed">自选锐评按时巡场；15:00 另行生成、保存量化选股报告并推送到同一群聊。</Text>
            </div>
          </Group>
          <Group gap="xs">
            <Badge color="teal" variant="light">
              {aiModelLabel}
            </Badge>
            <Badge color={watchlistFeishuEnabled ? 'teal' : 'gray'} variant="light">
              {watchlistFeishuEnabled ? '自动推送' : '仅本地展示'}
            </Badge>
            <Badge color={savedWatchlistMatches ? 'blue' : 'orange'} variant="light">
              {watchlistSync.statusLabel}
            </Badge>
          </Group>
        </Group>

        <WebWatchlistEditor
          watchlist={watchlist}
          onChange={watchlistSync.updateWatchlist}
          disabled={!savedAccountEmail}
        />

        {watchlistSync.status === 'account_required' ? (
          <Alert mt="sm" color="orange" variant="light" icon={<CloudOff size={17} />} title="先绑定同步账户">
            请先在上方填写并保存完整邮箱。绑定前不能增删自选，绑定后系统会自动合并当前设备与服务端名单，避免定时播报漏股。
          </Alert>
        ) : null}
        {watchlistSync.status === 'error' ? (
          <Alert mt="sm" color="red" variant="light" icon={<CloudOff size={17} />} title="自选同步失败">
            <Group justify="space-between" gap="sm">
              <Text size="sm">{watchlistSync.error || '服务端暂时不可用，本地自选已保留。'}</Text>
              <Button size="compact-xs" color="red" variant="light" leftSection={<RefreshCw size={13} />} onClick={watchlistSync.retry}>
                重试
              </Button>
            </Group>
          </Alert>
        ) : null}

        <div className="watchlist-feishu-switch-row">
          <Switch
            label="开启自选锐评与收盘选股飞书推送"
            description="服务端 FaaS 在交易日 10:00、11:30、14:00、15:00 播报自选；15:02 获取并持久化收盘因子快照、生成量化选股报告，失败时于 15:05、15:10 重试。"
            checked={watchlistFeishuEnabled}
            onChange={(event) => setWatchlistFeishuEnabled(event.currentTarget.checked)}
          />
        </div>

        <SimpleGrid cols={{ base: 1, md: 2 }} spacing="sm" mt="md">
          <TextInput
            label="订阅群 ID"
            description="支持数字群 ID 或 oc_ 开头的 open_chat_id；发送时会自动转换。"
            placeholder="7650… 或 oc_xxxxxxxxxxxxxxxx"
            value={watchlistFeishuChatId}
            leftSection={<MessageSquareText size={15} />}
            onChange={(event) => setWatchlistFeishuChatId(event.currentTarget.value)}
          />
          <TextInput
            label="平台访问地址"
            description="群成员可访问的网站根地址，用于拼接个股详情链接。"
            placeholder="https://stock.example.com"
            value={watchlistPlatformUrl}
            leftSection={<Link2 size={15} />}
            onChange={(event) => setWatchlistPlatformUrl(event.currentTarget.value)}
          />
        </SimpleGrid>

        <div className="watchlist-feishu-flow" aria-label="锐评群推送流程">
          <span>FaaS 定时巡场</span><i>→</i><span>自选锐评 + 15:00 量化选股</span><i>→</i><span>飞书群卡片</span><i>→</i><span>点击股票看详情</span>
        </div>
        <Text size="xs" c="dimmed" mt="xs">
          当前生成引擎：{aiModelLabel}（已停用外部大模型直连，统一基于实时行情快照与确定性规则生成）。
        </Text>

        <Group justify="space-between" align="flex-end" mt="md" gap="md">
          <Text size="xs" c="dimmed" className="watchlist-feishu-permission-note">
            机器人需已加入目标群，并具备 im:message 发送消息权限；自选增删会自动同步，订阅配置单独保存，Web 无需保持打开。
          </Text>
          <Group gap="xs" wrap="nowrap">
            <Button
              color="dark"
              leftSection={<Settings2 size={16} />}
              loading={saveWatchlistSubscriptionMutation.isPending}
              disabled={notificationQuery.isLoading || !notificationEmailValid || (watchlistFeishuEnabled && (!watchlistFeishuChatId.trim() || !watchlistPlatformUrl.trim()))}
              onClick={() => saveWatchlistSubscriptionMutation.mutate()}
            >
              保存订阅配置
            </Button>
            <Button
              color="teal"
              variant="light"
              leftSection={<Send size={16} />}
              loading={manualWatchlistNotificationMutation.isPending}
              disabled={!watchlist.length || !watchlistFeishuEnabled || !effectiveNotificationEmail || !watchlistFeishuChatId.trim() || !watchlistPlatformUrl.trim() || !savedWatchlistConfigMatches || !savedWatchlistMatches}
              onClick={() => manualWatchlistNotificationMutation.mutate(effectiveNotificationEmail)}
            >
              立即推送真实锐评
            </Button>
          </Group>
        </Group>
        {manualWatchlistNotificationMutation.data ? (
          <WatchlistCommentaryPreview response={manualWatchlistNotificationMutation.data} />
        ) : null}
      </Paper>
      ) : null}

      <Paper component="section" id="settings-parameters" tabIndex={-1} className="settings-card" withBorder>
        <Group justify="space-between" align="flex-start" mb="md">
          <div>
            <Text fw={650}>策略参数快照</Text>
            <Text size="sm" c="dimmed">这里展示后端当前数值过滤和仓位参数，板块过滤由上方账户权限过滤控制。</Text>
          </div>
          <ThemeIcon color="dark" variant="light"><Settings2 size={18} /></ThemeIcon>
        </Group>
        {configLoading ? <Text size="sm" c="dimmed">正在加载策略参数...</Text> : <ConfigPanel config={config} />}
      </Paper>
    </Stack>
  );
}
