import { api, ApiError } from './api'
import type { User } from './types'

const screen = document.querySelector<HTMLElement>('#auth-screen')!
const message = document.querySelector<HTMLElement>('#auth-message')!
const spinner = document.querySelector<HTMLElement>('#auth-spinner')!
const login = document.querySelector<HTMLAnchorElement>('#auth-login')!
const reload = document.querySelector<HTMLButtonElement>('#auth-reload')!
const demo = document.querySelector<HTMLButtonElement>('#auth-demo')!

type AuthActions = { loginLabel?: string; reload?: boolean; demo?: boolean }

function show(text: string, actions?: AuthActions) {
  screen.hidden = false
  message.textContent = text
  spinner.hidden = !!actions
  login.hidden = !actions?.loginLabel
  if (actions?.loginLabel) login.textContent = actions.loginLabel
  reload.hidden = !actions?.reload
  demo.hidden = !actions?.demo
}

function showError(error: unknown) {
  if (error instanceof ApiError && error.status === 403) {
    show(error.message, { loginLabel: '重新授权' })
  } else {
    show(error instanceof ApiError ? error.message : '加载失败，请检查网络连接', { reload: true })
  }
}

function showAnonymous(demoMode: boolean) {
  if (new URLSearchParams(location.search).has('login_error')) {
    show('飞书授权未完成', { loginLabel: '重新授权', demo: demoMode })
  } else if (demoMode) {
    show('请选择登录方式', { loginLabel: '使用飞书账号授权', demo: true })
  } else {
    show('正在前往飞书授权')
    location.replace(login.href)
  }
}

async function start() {
  // The signed-in user's profile already includes demo_mode.
  const config = api<{ demo_mode: boolean }>('/public-config').catch(() => null)
  let user: User
  try {
    user = await api<User>('/auth/me')
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      const settings = await config
      if (settings) showAnonymous(settings.demo_mode)
      else show('暂时无法读取登录配置', { reload: true })
    } else showError(error)
    return
  }

  show('正在打开工作台')
  const { mountWorkspace } = await import('./workspace')
  mountWorkspace(user, () => { screen.hidden = true }, error => {
    if (error instanceof ApiError && error.status === 401) showAnonymous(user.demo_mode)
    else if (error) showError(error)
    else show('已退出登录', { loginLabel: '使用飞书账号授权', demo: user.demo_mode })
  })
}

reload.addEventListener('click', () => location.reload())
demo.addEventListener('click', async () => {
  show('正在进入本地演示')
  try {
    await api('/auth/demo', 'POST')
    await start()
  } catch (error) { showError(error) }
})
void start().catch(showError)
