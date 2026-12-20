import { withMermaid } from 'vitepress-plugin-mermaid';

const enSidebar = [
  {
    text: 'How-To Guides',
    collapsed: false,
    items: [
      { text: 'Quick Start & Systemd', link: '/how-to/quick-start' },
      { text: 'macOS & Windows (WSL2)', link: '/how-to/desktop-macos-wsl' },
      { text: 'Agent-First Install', link: '/how-to/agent-install' },
      { text: 'Multi-Host Backends (SSH)', link: '/how-to/multi-host' },
      { text: 'Multi-User Bubblewrap Isolation', link: '/how-to/multi-user-isolation' },
      { text: 'Local Voice STT (faster-whisper)', link: '/how-to/voice-stt' },
    ],
  },
  {
    text: 'Explanation',
    collapsed: false,
    items: [
      { text: 'Architecture & Security Model', link: '/explanation/architecture' },
      { text: 'ADR-0001: Multi-User Isolation', link: '/adr/0001-multi-user-isolation' },
      { text: 'ADR-0002: Multi-Host Backends', link: '/adr/0002-multi-host-backends' },
      { text: 'ADR-0003: Self-Update & Resources', link: '/adr/0003-self-update' },
      { text: 'ADR-0004: Multi-Host Lifecycle & Cross-Platform', link: '/adr/0004-multi-host-lifecycle-and-cross-platform' },
      { text: 'ADR-0005: /status, Recovery & PyPI/GHCR', link: '/adr/0005-status-recovery-and-oss-distribution' },
    ],
  },
  {
    text: 'Reference',
    collapsed: false,
    items: [
      { text: 'Configuration & Environment', link: '/reference/configuration' },
    ],
  },
  {
    text: 'Project',
    items: [
      { text: 'Roadmap', link: '/roadmap' },
    ],
  },
];

const ruSidebar = [
  {
    text: 'Руководства (How-To)',
    collapsed: false,
    items: [
      { text: 'Быстрый старт и systemd', link: '/ru/how-to/quick-start' },
      { text: 'macOS и Windows (WSL2)', link: '/ru/how-to/desktop-macos-wsl' },
      { text: 'Установка AI-агентом', link: '/ru/how-to/agent-install' },
      { text: 'Мультихост-бэкенды (SSH)', link: '/ru/how-to/multi-host' },
      { text: 'Изоляция гостей (Bubblewrap)', link: '/ru/how-to/multi-user-isolation' },
      { text: 'Локальный голос (faster-whisper)', link: '/ru/how-to/voice-stt' },
    ],
  },
  {
    text: 'Архитектура',
    collapsed: false,
    items: [
      { text: 'Архитектура и модель угроз', link: '/ru/explanation/architecture' },
      { text: 'ADR-0001: Изоляция гостей (EN)', link: '/adr/0001-multi-user-isolation' },
      { text: 'ADR-0002: Мультихост-бэкенды (EN)', link: '/adr/0002-multi-host-backends' },
      { text: 'ADR-0003: Самообновление (EN)', link: '/adr/0003-self-update' },
      { text: 'ADR-0004: Жизненный цикл хостов и macOS/WSL (EN)', link: '/adr/0004-multi-host-lifecycle-and-cross-platform' },
      { text: 'ADR-0005: /status, восстановление и PyPI/GHCR (EN)', link: '/adr/0005-status-recovery-and-oss-distribution' },
    ],
  },
  {
    text: 'Справочник',
    collapsed: false,
    items: [
      { text: 'Конфигурация и переменные', link: '/ru/reference/configuration' },
    ],
  },
  {
    text: 'Проект',
    items: [
      { text: 'Дорожная карта (EN)', link: '/roadmap' },
    ],
  },
];

export default withMermaid({
  title: 'agy-tg',
  base: '/agy-tg/',
  cleanUrls: true,
  lastUpdated: false,
  srcExclude: ['session_state.md', 'session_log.md'],

  head: [
    ['link', { rel: 'icon', type: 'image/svg+xml', href: '/agy-tg/logo-mark.svg' }],
    ['meta', { name: 'theme-color', content: '#0e0f12', media: '(prefers-color-scheme: dark)' }],
    ['meta', { name: 'theme-color', content: '#f8f7f4', media: '(prefers-color-scheme: light)' }],
    ['meta', { property: 'og:type', content: 'website' }],
    ['meta', { property: 'og:title', content: 'agy-tg — Interactive Telegram Bridge for Google Antigravity ACP' }],
    ['meta', { property: 'og:description', content: 'Zero-Trust Telegram bridge for Google Antigravity with multi-topic workspaces, Bubblewrap guest isolation, quota shares, i18n, and local faster-whisper voice STT.' }],
  ],

  locales: {
    root: {
      label: 'English',
      lang: 'en-US',
      description: 'Interactive Telegram Bridge for Google Antigravity ACP',
      themeConfig: {
        nav: [
          { text: 'Quick Start', link: '/how-to/quick-start' },
          { text: 'Multi-Host', link: '/how-to/multi-host' },
          { text: 'Multi-User', link: '/how-to/multi-user-isolation' },
          { text: 'Voice STT', link: '/how-to/voice-stt' },
          { text: 'Config', link: '/reference/configuration' },
        ],
        sidebar: enSidebar,
        footer: {
          message: 'Released under the GNU AGPL-3.0-only License.',
          copyright: 'Fornax Project — Interactive Telegram Bridge for Google Antigravity',
        },
      },
    },
    ru: {
      label: 'Русский',
      lang: 'ru-RU',
      link: '/ru/',
      description: 'Интерактивный Telegram-мост для Google Antigravity ACP',
      themeConfig: {
        nav: [
          { text: 'Быстрый старт', link: '/ru/how-to/quick-start' },
          { text: 'Мультихост', link: '/ru/how-to/multi-host' },
          { text: 'Гости и bwrap', link: '/ru/how-to/multi-user-isolation' },
          { text: 'Голос STT', link: '/ru/how-to/voice-stt' },
          { text: 'Конфиг', link: '/ru/reference/configuration' },
        ],
        sidebar: ruSidebar,
        outline: { label: 'На этой странице' },
        docFooter: { prev: 'Предыдущая', next: 'Следующая' },
        darkModeSwitchLabel: 'Тема',
        sidebarMenuLabel: 'Меню',
        returnToTopLabel: 'Наверх',
        langMenuLabel: 'Сменить язык',
        footer: {
          message: 'Распространяется под лицензией GNU AGPL-3.0-only.',
          copyright: 'Fornax Project — Telegram-мост для Google Antigravity',
        },
      },
    },
  },

  themeConfig: {
    logo: { light: '/logo-mark-light.svg', dark: '/logo-mark.svg' },
    siteTitle: 'AGY-TG',
    socialLinks: [
      { icon: 'github', link: 'https://github.com/FornaxProject/agy-tg' },
    ],
    search: {
      provider: 'local',
    },
  },
});
