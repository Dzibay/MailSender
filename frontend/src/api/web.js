import { post, request } from './http'
import { getSession } from '../composables/useSession'

const qs = (params) => {
  const s = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== '' && v != null)).toString()
  return s ? `?${s}` : ''
}
// org_id из фильтров вкладок в кабинете не нужен — организация уже в адресе
const strip = ({ org_id: _org, ...rest } = {}) => rest

export const webApi = {
  me: () => request('/api/web/me'),
  login: (payload) => post('/api/web/login', payload),
  login2fa: (ticket, code) => post('/api/web/login/2fa', { ticket, code }),
  register: (payload) => post('/api/web/register', payload),
  forgot: (email) => post('/api/web/password/forgot', { email }),
  reset: (payload) => post('/api/web/password/reset', payload),
  invite: (token) => request(`/api/web/invites/${encodeURIComponent(token)}`),
  acceptInvite: (token) => post(`/api/web/invites/${encodeURIComponent(token)}/accept`),

  sendVerify: () => post('/api/web/me/verify/send'),
  verify: (code) => post('/api/web/me/verify', { code }),
  changePassword: (old, nw) => post('/api/web/me/password', { old, new: nw }),
  send2fa: () => post('/api/web/me/2fa/send'),
  enable2fa: (code) => post('/api/web/me/2fa/enable', { code }),
  disable2fa: (password) => post('/api/web/me/2fa/disable', { password }),
}

// Те же имена методов, что у adminApi: вкладки админки работают и в кабинете
export function orgApi(orgId) {
  const base = `/api/web/orgs/${orgId}`
  const del = (path) => request(`${base}${path}`, { method: 'DELETE' })
  return {
    members: () => request(`${base}/members`),
    billing: () => request(`${base}/billing`),
    topup: (amount) => post(`${base}/billing/topup`, { amount }),
    checkPayment: (id) => post(`${base}/billing/payments/${id}/check`),
    preflightChecks: () => request(`${base}/preflight`),
    preflightTest: (payload) => post(`${base}/preflight`, payload),
    templates: () => request(`${base}/templates`),
    template: (id, version) => request(`${base}/templates/${id}${version ? `?version=${version}` : ''}`),
    createTemplate: (payload) => post(`${base}/templates`, payload),
    saveTemplate: (id, payload) => post(`${base}/templates/${id}`, payload),
    setTemplateVersion: (id, version) => post(`${base}/templates/${id}/current`, { version }),
    deleteTemplate: (id) => del(`/templates/${id}`),
    previewTemplate: (payload) => post(`${base}/templates/preview`, payload),
    bestHours: () => request(`${base}/best-hours`),
    invite: (email, role) => post(`${base}/members`, { email, role }),
    revokeInvite: (id) => del(`/invites/${id}`),
    setRole: (userId, role) => post(`${base}/members/${userId}/role`, { role }),
    removeMember: (userId) => del(`/members/${userId}`),

    domains: () => request(`${base}/domains`),
    domain: (id) => request(`${base}/domains/${id}`),
    createDomain: (_org, domain) => post(`${base}/domains`, { domain }),
    checkDomain: (id) => post(`${base}/domains/${id}/check`),
    deleteDomain: (id) => del(`/domains/${id}`),
    testSend: (domainId, to, stream) => post(`${base}/test-send`, { domain_id: domainId, to, stream }),

    access: () => request(`${base}/access`),
    createAccess: (payload) => post(`${base}/access`, strip(payload)),
    setSmtpDisabled: (id, value) => post(`${base}/access/smtp/${id}/disabled`, { value }),
    revokeApiKey: (id) => post(`${base}/access/api/${id}/revoke`),

    messages: (filters) => request(`${base}/messages${qs(strip(filters))}`),
    message: (publicId) => request(`${base}/messages/${encodeURIComponent(publicId)}`),
    stats: (filters) => request(`${base}/stats${qs(strip(filters))}`),

    suppressions: (filters) => request(`${base}/suppressions${qs(strip(filters))}`),
    addSuppression: (payload) => post(`${base}/suppressions`, strip(payload)),
    importSuppressions: (payload) => post(`${base}/suppressions/import`, strip(payload)),
    deleteSuppression: (id) => del(`/suppressions/${id}`),
    exportSuppressions: async () => {
      const res = await fetch(`${base}/suppressions/export`, {
        headers: { Authorization: `Bearer ${getSession()}` }, cache: 'no-store',
      })
      if (!res.ok) throw new Error('export')
      const url = URL.createObjectURL(await res.blob())
      Object.assign(document.createElement('a'), { href: url, download: `suppressions-${orgId}.csv` }).click()
      URL.revokeObjectURL(url)
    },

    webhooks: () => request(`${base}/webhooks`),
    createWebhook: (payload) => post(`${base}/webhooks`, strip(payload)),
    updateWebhook: (id, payload) => request(`${base}/webhooks/${id}`, { method: 'PATCH', body: JSON.stringify(payload) }),
    deleteWebhook: (id) => del(`/webhooks/${id}`),
    testWebhook: (id) => post(`${base}/webhooks/${id}/test`),
    webhookSecret: (id) => post(`${base}/webhooks/${id}/secret`),
  }
}
