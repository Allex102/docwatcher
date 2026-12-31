import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { useForm } from 'react-hook-form'
import { z } from 'zod'
import { zodResolver } from '@hookform/resolvers/zod'
import { ArrowRight, KeyRound } from 'lucide-react'
import { login } from './api'
import { Brand, Feedback, Theme } from './ui'
import { Orb } from './Orb'

const fields = z.object({
  email: z.email('Проверьте адрес почты').optional(),
  tenant_id: z.uuid('Введите UUID организации').optional(),
  tenant_name: z.string().trim().min(1, 'Введите название организации').optional(),
  token: z.string().trim().length(43, 'Код должен содержать 43 символа').optional(),
  password: z.string().min(12, 'Пароль должен содержать от 12 до 128 символов').max(128),
})
type Mode = 'login' | 'register' | 'accept-invite'
export function Auth() {
  const [mode, setMode] = useState<Mode>('login')
  return (
    <div className="auth glow">
      <header className="bar">
        <Brand />
        <Theme />
      </header>
      <main>
        <Orb />
        <h1>
          {mode === 'login'
            ? 'С возвращением!'
            : mode === 'register'
              ? 'Новая организация'
              : 'Принять приглашение'}
        </h1>
        <p className="muted">
          {mode === 'login'
            ? 'Войдите в своё рабочее пространство'
            : mode === 'register'
              ? 'Создайте пространство для своей команды'
              : 'Укажите код и пароль учётной записи'}
        </p>
        <div className="panel">
          <div className="tabs">
            {mode !== 'accept-invite' && (
              <>
                <button aria-pressed={mode === 'login'} onClick={() => setMode('login')}>
                  Вход
                </button>
                <button aria-pressed={mode === 'register'} onClick={() => setMode('register')}>
                  Регистрация
                </button>
              </>
            )}
          </div>
          <Credentials key={mode} mode={mode} />
        </div>
        <button
          className="link"
          onClick={() => setMode(mode === 'accept-invite' ? 'login' : 'accept-invite')}
        >
          <KeyRound />
          {mode === 'accept-invite' ? 'Вернуться ко входу' : 'У меня есть приглашение'}
        </button>
      </main>
    </div>
  )
}
function Credentials({ mode }: { mode: Mode }) {
  const {
    register,
    handleSubmit,
    formState: { errors },
  } = useForm<z.infer<typeof fields>>({ resolver: zodResolver(fields) })
  const submit = useMutation({
    mutationFn: async (values: z.infer<typeof fields>) => {
      const pair = await login(mode, values)
      localStorage.setItem('tenant', pair.tenant_id)
    },
  })
  return (
    <form className="stack" onSubmit={handleSubmit((values) => submit.mutate(values))}>
      {mode === 'login' && (
        <label>
          ID организации
          <input
            {...register('tenant_id')}
            required
            defaultValue={localStorage.getItem('tenant') ?? ''}
            placeholder="UUID организации"
          />
        </label>
      )}
      {mode === 'register' && (
        <label>
          Организация
          <input
            {...register('tenant_name')}
            required
            maxLength={128}
            placeholder="Название компании"
          />
        </label>
      )}
      {mode === 'accept-invite' ? (
        <label>
          Код приглашения
          <input {...register('token')} required autoComplete="off" />
        </label>
      ) : (
        <label>
          Электронная почта
          <input
            type="email"
            autoComplete="username"
            required
            {...register('email')}
            placeholder="name@company.ru"
          />
        </label>
      )}
      <label>
        Пароль
        <input
          required
          type="password"
          autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
          {...register('password')}
          placeholder="От 12 символов"
          maxLength={128}
        />
      </label>
      {Object.values(errors).map((e) => (
        <span role="alert" key={e.message}>
          {e.message}
        </span>
      ))}
      <Feedback error={submit.error} />
      <button className="primary" disabled={submit.isPending}>
        {mode === 'login'
          ? 'Войти'
          : mode === 'register'
            ? 'Создать организацию'
            : 'Присоединиться'}
        <ArrowRight />
      </button>
    </form>
  )
}
