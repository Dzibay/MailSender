import { post, request } from './http'
import { getAdminSession } from '../composables/useSession'

const qs = (params) => {
  const s = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== '' && v != null)).toString()
  return s ? `?${s}` : ''
}

export const adminApi = {
  login: (password) => post('/api/admin/login', { password }),
  login2fa: (ticket, code) => post('/api/admin/login/2fa', { ticket, code }),
  settings: () => request('/api/admin/settings'),
  saveSettings: (values) => post('/api/admin/settings', { values }),
  settingsTestMail: (to) => post('/api/admin/settings/test-mail', { to }),
  overview: () => request('/api/admin/overview'),
  clients: () => request('/api/admin/clients'),
  createClient: (payload) => post('/api/admin/clients', payload),
  setClientStatus: (id, status, reason = '') => post(`/api/admin/clients/${id}/status`, { status, reason }),
  audit: () => request('/api/admin/audit'),
  telegramTest: () => post('/api/admin/telegram/test'),
  alertTest: () => post('/api/admin/alerts/test'),

  // домены отправки
  domains: (orgId) => request(`/api/admin/domains${qs({ org_id: orgId })}`),
  domain: (id) => request(`/api/admin/domains/${id}`),
  createDomain: (orgId, domain) => post('/api/admin/domains', { org_id: orgId, domain }),
  checkDomain: (id) => post(`/api/admin/domains/${id}/check`),
  setDomainManual: (id, value) => post(`/api/admin/domains/${id}/manual`, { value }),
  deleteDomain: (id) => request(`/api/admin/domains/${id}`, { method: 'DELETE' }),
  testSend: (domainId, to, stream) => post('/api/admin/test-send', { domain_id: domainId, to, stream }),

  // доступы: SMTP-учётки и API-ключи
  access: (orgId) => request(`/api/admin/access${qs({ org_id: orgId })}`),
  createAccess: (payload) => post('/api/admin/access', payload),
  setSmtpDisabled: (id, value) => post(`/api/admin/access/smtp/${id}/disabled`, { value }),
  revokeApiKey: (id) => post(`/api/admin/access/api/${id}/revoke`),

  // журнал писем
  messages: (filters) => request(`/api/admin/messages${qs(filters)}`),
  message: (publicId) => request(`/api/admin/messages/${encodeURIComponent(publicId)}`),

  // почтовые узлы и IP
  infra: () => request('/api/admin/infra'),
  saveNode: (payload) => post('/api/admin/infra/nodes', payload),
  setNodeEnabled: (id, value) => post(`/api/admin/infra/nodes/${id}/enabled`, { value }),
  saveIp: (payload) => post('/api/admin/infra/ips', payload),

  // статистика, подавления, вебхуки
  stats: (filters) => request(`/api/admin/stats${qs(filters)}`),
  suppressions: (filters) => request(`/api/admin/suppressions${qs(filters)}`),
  addSuppression: (payload) => post('/api/admin/suppressions', payload),
  importSuppressions: (payload) => post('/api/admin/suppressions/import', payload),
  deleteSuppression: (id) => request(`/api/admin/suppressions/${id}`, { method: 'DELETE' }),
  webhooks: (orgId) => request(`/api/admin/webhooks${qs({ org_id: orgId })}`),
  createWebhook: (payload) => post('/api/admin/webhooks', payload),
  updateWebhook: (id, payload) => request(`/api/admin/webhooks/${id}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  deleteWebhook: (id) => request(`/api/admin/webhooks/${id}`, { method: 'DELETE' }),
  testWebhook: (id) => post(`/api/admin/webhooks/${id}/test`),
  webhookSecret: (id) => post(`/api/admin/webhooks/${id}/secret`),
}

// CSV отдаётся файлом, а не JSON — качаем отдельно с тем же токеном
export async function downloadSuppressions(orgId) {
  const res = await fetch(`/api/admin/suppressions/export?org_id=${orgId}`, {
    headers: { Authorization: `Bearer ${getAdminSession()}` }, cache: 'no-store',
  })
  if (!res.ok) throw new Error('export')
  const url = URL.createObjectURL(await res.blob())
  const a = Object.assign(document.createElement('a'), { href: url, download: `suppressions-${orgId}.csv` })
  a.click()
  URL.revokeObjectURL(url)
}
