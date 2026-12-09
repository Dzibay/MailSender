import { post, request } from './http'

export const webApi = {
  me: () => request('/api/web/me'),
  login: (payload) => post('/api/web/login', payload),
  register: (payload) => post('/api/web/register', payload),
}
