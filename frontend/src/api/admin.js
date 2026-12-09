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
  dashboard: () => request('/api/admin/dashboard'),
  resolveAlert: (id) => post(`/api/admin/alerts/${id}/resolve`),
  servers: () => request('/api/admin/servers'),
  addServer: (payload) => post('/api/admin/servers', payload),
  retryServer: (id) => post(`/api/admin/servers/${id}/retry`),
  deleteServer: (id) => request(`/api/admin/servers/${id}`, { method: 'DELETE' }),
  serverDns: (id) => post(`/api/admin/servers/${id}/dns-check`),
  nodeWarmup: (id, force = false) => post(`/api/admin/nodes/${id}/warmup`, { force }),
  flow: () => request('/api/admin/flow'),
  saveFlow: (stream, links) => post(`/api/admin/flow/${stream}`, { links }),
  setFailover: (stream, exit) => post('/api/admin/flow/failover', { stream, exit }),
  setIpPool: (id, pool) => post(`/api/admin/infra/ips/${id}/pool`, { pool }),
  setNodeOwner: (id, orgId) => post(`/api/admin/nodes/${id}/owner`, { org_id: orgId }),
  clients: () => request('/api/admin/clients'),
  updateClient: (id, payload) => post(`/api/admin/clients/${id}`, payload),
  clientBilling: (id) => request(`/api/admin/clients/${id}/billing`),
  clientPassword: (id, password) => post(`/api/admin/clients/${id}/password`, { password }),
  adjustBalance: (id, amount, note) => post(`/api/admin/clients/${id}/balance`, { amount, note }),
  scoreClients: () => post('/api/admin/clients/score'),
  tariffs: () => request('/api/admin/tariffs'),
  createTariff: (payload) => post('/api/admin/tariffs', payload),
  updateTariff: (id, payload) => post(`/api/admin/tariffs/${id}`, payload),
  deleteTariff: (id) => request(`/api/admin/tariffs/${id}`, { method: 'DELETE' }),
  preflightChecks: (filters = {}) => request(`/api/admin/preflight${qs(filters)}`),
  preflightTest: (payload) => post('/api/admin/preflight/test', payload),
  templates: (orgId) => request(`/api/admin/templates${qs({ org_id: orgId })}`),
  template: (id, version) => request(`/api/admin/templates/${id}${qs({ version })}`),
  createTemplate: (payload) => post('/api/admin/templates', payload),
  saveTemplate: (id, payload) => post(`/api/admin/templates/${id}`, payload),
  setTemplateVersion: (id, version) => post(`/api/admin/templates/${id}/current`, { version }),
  deleteTemplate: (id) => request(`/api/admin/templates/${id}`, { method: 'DELETE' }),
  previewTemplate: (payload) => post('/api/admin/templates/preview', payload),
  bestHours: (orgId) => request(`/api/admin/best-hours${qs({ org_id: orgId })}`),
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
  setIpStatus: (id, status) => post(`/api/admin/infra/ips/${id}/status`, { status }),
  checkPtr: (id) => post(`/api/admin/infra/ips/${id}/check-ptr`),
  externals: () => request('/api/admin/infra/external'),
  saveExternal: (id, payload) => post(id ? `/api/admin/infra/external/${id}` : '/api/admin/infra/external', payload),
  setExternalEnabled: (id, value) => post(`/api/admin/infra/external/${id}/enabled`, { value }),
  checkExternal: (id) => post(`/api/admin/infra/external/${id}/check`),
  deleteExternal: (id) => request(`/api/admin/infra/external/${id}`, { method: 'DELETE' }),
  setWarmupLimit: (ipId, provider, maxPerHour) =>
    post('/api/admin/infra/warmup-limits', { ip_id: ipId, provider, max_per_hour: maxPerHour }),

  // выходы, правила маршрутизации, очереди KumoMTA
  exits: () => request('/api/admin/exits'),
  reputation: () => request('/api/admin/reputation'),
  dnsblCheck: () => post('/api/admin/reputation/dnsbl/check', {}),
  saveMailbox: (id, body) => post(id ? `/api/admin/reputation/mailboxes/${id}` : '/api/admin/reputation/mailboxes', body),
  deleteMailbox: (id) => request(`/api/admin/reputation/mailboxes/${id}`, { method: 'DELETE' }),
  checkMailbox: (id) => post(`/api/admin/reputation/mailboxes/${id}/check`, {}),
  placementRun: () => post('/api/admin/reputation/placement/run', {}),
  placementCheck: () => post('/api/admin/reputation/placement/check', {}),
  googleFetch: () => post('/api/admin/reputation/google/fetch', {}),
  addBlock: (body) => post('/api/admin/exits/blocks', body),
  liftBlock: (id) => post(`/api/admin/exits/blocks/${id}/lift`, {}),
  saveRule: (id, payload) => post(id ? `/api/admin/routing/rules/${id}` : '/api/admin/routing/rules', payload),
  deleteRule: (id) => request(`/api/admin/routing/rules/${id}`, { method: 'DELETE' }),
  testExit: (exit, domainId, to) => post('/api/admin/exits/test', { exit, domain_id: domainId, to }),
  queues: () => request('/api/admin/queues'),
  suspendQueue: (payload) => post('/api/admin/queues/suspend', payload),
  resumeQueue: (nodeId, id) => post('/api/admin/queues/resume', { node_id: nodeId, id }),
  bounceQueue: (payload) => post('/api/admin/queues/bounce', payload),
  setClientLimit: (id, dailyLimit) => post(`/api/admin/clients/${id}/limit`, { daily_limit: dailyLimit }),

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
