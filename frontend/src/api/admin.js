import { post, request } from './http'

const qs = (params) => {
  const s = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== '' && v != null)).toString()
  return s ? `?${s}` : ''
}

export const adminApi = {
  login: (password) => post('/api/admin/login', { password }),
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
}
