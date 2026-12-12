import { activityApi } from './activity';
import {
  adminApi,
  backupsApi,
  checkHealth,
  jobsApi,
  settingsApi,
  setupApi,
  telemetryApi,
} from './admin';
import { artifactsApi } from './artifacts';
import { authApi, orgsApi, preferencesApi, profileApi, securityApi } from './auth';
import { entitiesApi, graphApi } from './graph';
import { memoryApi, rawCapturesApi, sessionApi, sourceImportsApi, synthesisApi } from './memory';
import { netApi } from './net';
import { ragApi, searchApi } from './search';
import { sourcesApi } from './sources';
import { epicsApi, metricsApi, projectsApi, tasksApi } from './work-items';

export const api = {
  artifacts: artifactsApi,
  entities: entitiesApi,
  rawCaptures: rawCapturesApi,
  memory: memoryApi,
  sourceImports: sourceImportsApi,
  synthesis: synthesisApi,
  search: searchApi,
  graph: graphApi,
  checkHealth,
  admin: adminApi,
  telemetry: telemetryApi,
  jobs: jobsApi,
  backups: backupsApi,
  auth: authApi,
  security: securityApi,
  preferences: preferencesApi,
  profile: profileApi,
  session: sessionApi,
  orgs: orgsApi,
  tasks: tasksApi,
  projects: projectsApi,
  epics: epicsApi,
  sources: sourcesApi,
  rag: ragApi,
  metrics: metricsApi,
  setup: setupApi,
  settings: settingsApi,
  activity: activityApi,
  net: netApi,
};
