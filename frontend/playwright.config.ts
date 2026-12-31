import { defineConfig } from '@playwright/test'
const baseURL = process.env.E2E_URL ?? 'http://127.0.0.1:15173'
export default defineConfig({
  testDir: 'e2e',
  workers: 1,
  use: { baseURL, launchOptions: { executablePath: process.env.CHROMIUM_PATH } },
  webServer: process.env.E2E_URL
    ? undefined
    : { command: 'npm run dev -- --host 127.0.0.1 --port 15173 --strictPort', url: baseURL },
})
