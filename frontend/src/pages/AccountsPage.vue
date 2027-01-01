<template>
  <div>
    <!-- Page Header -->
    <div class="d-flex flex-wrap align-center justify-space-between ga-3 mb-5">
      <div>
        <h1 class="page-heading">Google Accounts</h1>
        <div class="text-body-2 text-medium-emphasis">
          Manage connected Google Drive accounts, OAuth health, storage quota, and pending Takeout
          exports
        </div>
      </div>

      <div class="d-flex flex-wrap align-center ga-2">
        <v-btn
          v-if="accounts.length > 0"
          variant="tonal"
          color="primary"
          prepend-icon="mdi-cloud-refresh-outline"
          :loading="checkingAllDrive"
          :disabled="!status?.config.oauth_configured || enabledAccountsCount === 0"
          data-testid="check-all-drive-btn"
          @click="checkAllDrive"
        >
          Check All Drive
        </v-btn>
        <v-btn
          variant="flat"
          color="primary"
          prepend-icon="mdi-plus"
          :disabled="!status?.config.oauth_configured"
          data-testid="open-connect-dialog-btn"
          @click="openConnectDialog"
        >
          Connect Account
        </v-btn>
      </div>
    </div>

    <!-- Read-Only Scope Upgrade Alert Banner -->
    <v-alert
      v-if="scopeUpgradeAccounts.length > 0"
      type="warning"
      variant="tonal"
      rounded="xl"
      class="mb-5"
      data-testid="scope-upgrade-banner"
    >
      <div class="font-weight-medium mb-1">
        Reconnect required for Drive deletion on
        {{ scopeUpgradeAccounts.map((a) => a.name).join(', ') }}
      </div>
      <div class="text-body-2">
        <code class="mono-code">DELETE_FROM_DRIVE=true</code> is enabled, but these account(s) were
        authorized with read-only Google Drive access (<code class="mono-code">drive.readonly</code>).
        Click <strong>Reconnect</strong> on each flagged account to grant Drive delete permissions,
        or set <code class="mono-code">DELETE_FROM_DRIVE=false</code>.
      </div>
    </v-alert>

    <!-- Stale Takeout Renewal Alert Banner -->
    <v-alert
      v-if="staleAccounts.length > 0"
      type="warning"
      variant="tonal"
      rounded="xl"
      class="mb-5"
      data-testid="stale-exports-banner"
    >
      <div class="d-flex flex-wrap align-center justify-space-between ga-3">
        <div>
          <div class="font-weight-medium mb-1">
            Google Takeout renewal needed for
            {{ staleAccounts.map((a) => a.name).join(', ') }}
          </div>
          <div class="text-body-2">
            No new Takeout export has been processed within the
            <strong>{{ staleThresholdDays }}-day</strong> alert window. Google Takeout schedules
            expire after 1 year — verify or restart scheduled exports for the flagged account(s).
          </div>
        </div>
        <v-btn
          variant="tonal"
          color="warning"
          size="small"
          prepend-icon="mdi-open-in-new"
          href="https://takeout.google.com/"
          target="_blank"
          rel="noopener noreferrer"
          data-testid="open-takeout-renewal-btn"
        >
          Open Google Takeout
        </v-btn>
      </div>
    </v-alert>

    <!-- Empty State -->
    <v-card
      v-if="accounts.length === 0"
      class="md3-card pa-8 text-center"
      data-testid="accounts-empty-state"
    >
      <v-avatar color="primary" variant="tonal" size="56" rounded="xl" class="mb-4">
        <v-icon icon="mdi-google-drive" size="28" />
      </v-avatar>
      <div class="text-h6 font-weight-bold mb-2">No Google accounts connected yet</div>
      <div class="text-body-2 text-medium-emphasis mx-auto mb-5" style="max-width: 480px">
        Connect one or more Google accounts via OAuth 2.0 to automatically fetch scheduled Google
        Photos Takeout archives, or drop <code class="mono-code">.zip</code> /
        <code class="mono-code">.tgz</code> files into
        <code class="mono-code">/staging</code> for local-only mode.
      </div>
      <div
        v-if="status && !status.config.auth_enabled && status.config.oauth_redirect_uri"
        class="mb-5"
      >
        <div class="text-caption text-medium-emphasis mb-1">Authorized Redirect URI</div>
        <v-chip
          size="small"
          variant="tonal"
          append-icon="mdi-content-copy"
          class="mono-code cursor-pointer"
          data-testid="redirect-uri-chip"
          @click="copyRedirectUri"
        >
          {{ status.config.oauth_redirect_uri }}
          <v-tooltip activator="parent" location="bottom">Copy Authorized Redirect URI</v-tooltip>
        </v-chip>
      </div>
      <v-btn
        variant="flat"
        color="primary"
        size="large"
        prepend-icon="mdi-plus-circle-outline"
        :disabled="!status?.config.oauth_configured"
        data-testid="empty-connect-account-btn"
        @click="openConnectDialog"
      >
        Connect Google Account
      </v-btn>
    </v-card>

    <!-- Unified Per-Account Cards -->
    <v-row v-else data-testid="accounts-grid">
      <v-col
        v-for="acc in accounts"
        :key="acc.id"
        cols="12"
        lg="6"
      >
        <v-card
          :class="['md3-card h-100 d-flex flex-column', { 'account-card--disabled': !acc.enabled }]"
          :data-testid="`account-card-${acc.name}`"
        >
          <!-- Card Header: Identity, Status Chips, Enabled Switch -->
          <div class="pa-4 pa-sm-5 pb-3">
            <div class="d-flex align-start justify-space-between ga-3">
              <div class="d-flex align-center ga-3 min-w-0">
                <v-avatar
                  :color="
                    !acc.enabled
                      ? 'secondary'
                      : acc.status === 'healthy'
                        ? 'primary'
                        : acc.status === 'needs_reauth'
                          ? 'warning'
                          : 'error'
                  "
                  variant="tonal"
                  size="40"
                  rounded="lg"
                  class="flex-shrink-0 font-weight-bold text-subtitle-1"
                >
                  {{ acc.name.slice(0, 1).toUpperCase() }}
                </v-avatar>
                <div class="min-w-0">
                  <div class="text-subtitle-1 font-weight-bold text-truncate">
                    {{ acc.name }}
                  </div>
                  <div class="text-caption text-medium-emphasis text-truncate">
                    {{ acc.email || '—' }}
                  </div>
                </div>
              </div>

              <div class="d-flex align-center ga-1 flex-shrink-0">
                <span class="text-caption text-medium-emphasis d-none d-sm-inline">
                  {{ acc.enabled ? 'Enabled' : 'Paused' }}
                </span>
                <v-switch
                  :model-value="acc.enabled"
                  color="primary"
                  hide-details
                  density="compact"
                  inset
                  :aria-label="`Enable ${acc.name}`"
                  :data-testid="`toggle-enabled-${acc.name}`"
                  @update:model-value="(val) => toggleEnabled(acc, Boolean(val))"
                />
              </div>
            </div>

            <!-- Status & Health Chips -->
            <div class="d-flex flex-wrap align-center ga-2 mt-3">
              <v-chip
                size="small"
                variant="tonal"
                :color="
                  acc.status === 'healthy'
                    ? 'success'
                    : acc.status === 'needs_reauth'
                      ? 'warning'
                      : 'error'
                "
                :prepend-icon="
                  acc.status === 'healthy'
                    ? 'mdi-check-circle-outline'
                    : acc.status === 'needs_reauth'
                      ? 'mdi-key-alert-outline'
                      : 'mdi-alert-circle-outline'
                "
                :data-testid="`account-status-chip-${acc.name}`"
              >
                {{
                  acc.status === 'healthy'
                    ? 'Healthy'
                    : acc.status === 'needs_reauth'
                      ? 'Needs Re-auth'
                      : 'Error'
                }}
              </v-chip>

              <v-chip
                v-if="!acc.enabled"
                size="small"
                variant="tonal"
                color="secondary"
                prepend-icon="mdi-pause-circle-outline"
                :data-testid="`account-disabled-chip-${acc.name}`"
              >
                Paused
              </v-chip>

              <v-chip
                v-if="acc.stale_export"
                size="small"
                variant="tonal"
                color="warning"
                prepend-icon="mdi-calendar-alert"
                :data-testid="`stale-export-badge-${acc.name}`"
              >
                Takeout Stale ({{ acc.days_since_export }}d)
                <v-tooltip activator="parent" location="top">
                  {{ staleTooltip(acc) }}
                </v-tooltip>
              </v-chip>

              <v-chip
                v-if="acc.needs_scope_upgrade"
                size="small"
                variant="tonal"
                color="warning"
                prepend-icon="mdi-lock-alert-outline"
                :data-testid="`scope-upgrade-badge-${acc.name}`"
              >
                Read-only Scope
                <v-tooltip activator="parent" location="top">
                  Connected with drive.readonly while DELETE_FROM_DRIVE=true — click Reconnect to
                  grant Drive delete permissions
                </v-tooltip>
              </v-chip>
            </div>

            <!-- Read-Only Scope Upgrade Inline Notice -->
            <v-alert
              v-if="acc.needs_scope_upgrade"
              type="warning"
              variant="tonal"
              density="compact"
              rounded="lg"
              class="mt-3 mb-0"
              :data-testid="`account-scope-warning-${acc.name}`"
            >
              <div class="text-caption">
                Connected with read-only Drive scope (<code class="mono-code">drive.readonly</code>).
                Click <strong>Reconnect</strong> below to grant delete permissions for
                <code class="mono-code">DELETE_FROM_DRIVE=true</code>.
              </div>
            </v-alert>

            <!-- Account Error / Re-auth Alert -->
            <v-alert
              v-if="acc.last_error"
              :type="acc.status === 'needs_reauth' ? 'warning' : 'error'"
              variant="tonal"
              density="compact"
              rounded="lg"
              class="mt-3 mb-0"
              :data-testid="`account-error-${acc.name}`"
            >
              <div class="text-caption">{{ acc.last_error }}</div>
            </v-alert>
          </div>

          <v-divider />

          <!-- Sync Metadata & Inline Drive Folder -->
          <div class="px-4 px-sm-5 py-4">
            <div class="account-sync-grid mb-3">
              <div class="min-w-0">
                <div class="text-overline text-medium-emphasis">Last Sync</div>
                <div class="text-body-2 font-weight-medium text-truncate">
                  {{ formatDateTime(acc.last_sync_at) }}
                </div>
              </div>
              <div class="min-w-0">
                <div class="text-overline text-medium-emphasis">Last Export</div>
                <div
                  :class="[
                    'text-body-2 font-weight-medium text-truncate',
                    acc.stale_export ? 'text-warning' : '',
                  ]"
                  :data-testid="`last-export-${acc.name}`"
                >
                  {{ acc.last_export_at ? formatShortDate(acc.last_export_at) : 'Never' }}
                  <v-tooltip v-if="acc.last_export_at" activator="parent" location="top">
                    Last completed Takeout export: {{ formatDateTime(acc.last_export_at) }}
                  </v-tooltip>
                </div>
              </div>
            </div>

            <div class="d-flex align-center ga-2">
              <v-text-field
                v-model="folderDrafts[acc.id]"
                label="Drive Takeout Folder"
                prepend-inner-icon="mdi-folder-outline"
                density="compact"
                variant="outlined"
                hide-details
                class="mono-code flex-grow-1"
                :aria-label="`Drive folder for ${acc.name}`"
                :data-testid="`folder-input-${acc.name}`"
                @keyup.enter="folderDrafts[acc.id] !== acc.drive_folder && saveFolder(acc)"
              />
              <v-btn
                variant="tonal"
                color="primary"
                size="small"
                prepend-icon="mdi-content-save-outline"
                :disabled="!(folderDrafts[acc.id] || '').trim() || folderDrafts[acc.id] === acc.drive_folder"
                :aria-label="`Save folder for ${acc.name}`"
                :data-testid="`folder-save-${acc.name}`"
                @click="saveFolder(acc)"
              >
                Save
              </v-btn>
            </div>
          </div>

          <v-divider />

          <!-- Integrated Google Drive Quota & Pending Exports Section -->
          <div
            class="px-4 px-sm-5 py-4 flex-grow-1 d-flex flex-column justify-space-between"
            :data-testid="`drive-account-card-${acc.name}`"
          >
            <div>
              <div class="d-flex flex-wrap align-center justify-space-between ga-2 mb-3">
                <div class="d-flex align-center ga-2 min-w-0">
                  <v-icon icon="mdi-google-drive" size="16" color="primary" />
                  <span class="text-overline text-medium-emphasis">Google Drive</span>
                </div>
                <div class="d-flex flex-wrap align-center ga-1">
                  <v-btn
                    v-if="(acc.completed_batches_count ?? 0) > 0"
                    variant="text"
                    size="x-small"
                    color="warning"
                    prepend-icon="mdi-backup-restore"
                    :disabled="status?.running"
                    :aria-label="`Clear synced batches for ${acc.name}`"
                    :data-testid="`reset-all-batches-btn-${acc.name}`"
                    @click="openResetBatchDialog(acc, null)"
                  >
                    Clear Synced ({{ acc.completed_batches_count }})
                    <v-tooltip activator="parent" location="top">
                      Clear completed batch flags so exports can be reprocessed on the next sync
                    </v-tooltip>
                  </v-btn>
                  <v-btn
                    variant="tonal"
                    size="x-small"
                    color="primary"
                    prepend-icon="mdi-refresh"
                    :loading="Boolean(checkingAccountDrive[acc.id])"
                    :disabled="!status?.config.oauth_configured || checkingAllDrive"
                    :data-testid="`check-drive-btn-${acc.name}`"
                    @click="checkSingleDrive(acc)"
                  >
                    Check Drive
                  </v-btn>
                </div>
              </div>

              <!-- Not checked yet -->
              <div
                v-if="!driveStatuses[acc.id]"
                class="border rounded-lg pa-3 text-caption text-medium-emphasis"
                :data-testid="`drive-unchecked-${acc.name}`"
              >
                Not checked yet — click <strong>Check Drive</strong> to inspect storage quota and
                pending Takeout batches in <code class="mono-code">/{{ acc.drive_folder }}</code>.
              </div>

              <!-- Drive Check Error / Needs Re-auth -->
              <v-alert
                v-else-if="!driveStatuses[acc.id].ok"
                :type="driveStatuses[acc.id].error_kind === 'needs_reauth' ? 'warning' : 'error'"
                variant="tonal"
                density="compact"
                rounded="lg"
                class="mb-0"
                :data-testid="`drive-error-${acc.name}`"
              >
                <div class="text-caption">
                  {{ driveStatuses[acc.id].error || 'Failed to inspect Google Drive' }}
                </div>
              </v-alert>

              <!-- Loaded Drive Telemetry -->
              <template v-else>
                <!-- Drive Storage Quota -->
                <div
                  v-if="driveStatuses[acc.id].quota"
                  class="mb-3"
                  :data-testid="`drive-quota-${acc.name}`"
                >
                  <div class="d-flex flex-wrap align-center justify-space-between ga-2 mb-1">
                    <span class="text-caption font-weight-medium text-medium-emphasis">
                      Storage Quota
                    </span>
                    <v-chip
                      size="x-small"
                      variant="tonal"
                      :color="quotaColor(driveStatuses[acc.id].quota!.status)"
                      class="font-weight-medium"
                    >
                      <template v-if="driveStatuses[acc.id].quota!.used_percent != null">
                        {{ driveStatuses[acc.id].quota!.used_percent }}% used
                      </template>
                      <template v-else-if="driveStatuses[acc.id].quota!.status === 'unlimited'">
                        Unlimited
                      </template>
                      <template v-else>Unknown</template>
                    </v-chip>
                  </div>

                  <v-progress-linear
                    v-if="driveStatuses[acc.id].quota!.used_percent != null"
                    :model-value="driveStatuses[acc.id].quota!.used_percent!"
                    :color="quotaColor(driveStatuses[acc.id].quota!.status)"
                    height="7"
                    rounded
                    class="mb-1"
                  />

                  <div class="d-flex flex-wrap align-center justify-space-between ga-2 text-caption text-medium-emphasis">
                    <span v-if="driveStatuses[acc.id].quota!.limit_bytes != null">
                      <strong class="text-high-emphasis">
                        {{ formatBytes(driveStatuses[acc.id].quota!.free_bytes) }} free
                      </strong>
                      of {{ formatBytes(driveStatuses[acc.id].quota!.limit_bytes) }}
                    </span>
                    <span v-else-if="driveStatuses[acc.id].quota!.usage_bytes != null">
                      {{ formatBytes(driveStatuses[acc.id].quota!.usage_bytes) }} used
                    </span>
                    <span v-if="(driveStatuses[acc.id].quota!.trash_bytes ?? 0) > 0">
                      Trash: {{ formatBytes(driveStatuses[acc.id].quota!.trash_bytes) }}
                    </span>
                  </div>
                </div>

                <!-- Registered Folder (/Takeout) Size & File Count -->
                <div
                  v-if="driveStatuses[acc.id].folder"
                  class="border rounded-lg pa-3 mb-3"
                  :data-testid="`drive-folder-summary-${acc.name}`"
                >
                  <div class="d-flex flex-wrap align-center justify-space-between ga-2">
                    <div class="d-flex align-center ga-2 min-w-0">
                      <v-icon icon="mdi-folder-zip-outline" size="16" color="primary" />
                      <code class="mono-code text-caption font-weight-medium text-truncate">
                        /{{ driveStatuses[acc.id].folder!.path }}
                      </code>
                    </div>
                    <span
                      v-if="driveStatuses[acc.id].folder!.found"
                      class="text-caption font-weight-bold text-high-emphasis"
                      :data-testid="`drive-folder-bytes-${acc.name}`"
                    >
                      {{ formatBytes(driveStatuses[acc.id].folder!.total_bytes) }}
                    </span>
                    <v-chip v-else size="x-small" variant="tonal" color="secondary">
                      Folder not found
                    </v-chip>
                  </div>
                  <div
                    v-if="driveStatuses[acc.id].folder!.found"
                    class="text-caption text-medium-emphasis mt-1"
                  >
                    {{ driveStatuses[acc.id].folder!.total_files.toLocaleString() }}
                    {{ driveStatuses[acc.id].folder!.total_files === 1 ? 'file' : 'files' }}
                    <span v-if="driveStatuses[acc.id].folder!.zip_count > 0">
                      · {{ driveStatuses[acc.id].folder!.zip_count }}
                      {{ driveStatuses[acc.id].folder!.zip_count === 1 ? 'archive' : 'archives' }}
                      ({{ formatBytes(driveStatuses[acc.id].folder!.zip_bytes) }})
                    </span>
                  </div>
                </div>

                <!-- Pending & Detected Takeout Batches -->
                <div :data-testid="`drive-batches-${acc.name}`">
                  <div class="d-flex align-center justify-space-between mb-1">
                    <span class="text-caption font-weight-medium text-medium-emphasis">
                      Takeout Batches
                    </span>
                    <span
                      v-if="(driveStatuses[acc.id].summary?.pending_batches ?? 0) > 0"
                      class="text-caption text-primary font-weight-medium"
                    >
                      {{ driveStatuses[acc.id].summary!.pending_batches }} pending
                      ({{ formatBytes(driveStatuses[acc.id].summary!.pending_bytes) }})
                    </span>
                  </div>

                  <div
                    v-if="driveStatuses[acc.id].batches.length > 0"
                    class="d-flex flex-column ga-2"
                  >
                    <div
                      v-for="batch in driveStatuses[acc.id].batches"
                      :key="batch.batch_id"
                      class="d-flex flex-wrap align-center justify-space-between ga-2 py-1 border-t text-caption"
                      :data-testid="`drive-batch-${acc.name}-${batch.batch_id}`"
                    >
                      <div class="min-w-0">
                        <div class="mono-code font-weight-medium text-truncate">
                          {{ batch.batch_id }}
                        </div>
                        <div class="text-medium-emphasis">
                          {{ batch.parts_count }} {{ batch.parts_count === 1 ? 'part' : 'parts' }}
                          · {{ formatBytes(batch.total_bytes) }}
                        </div>
                      </div>
                      <div class="d-flex align-center ga-2 flex-shrink-0">
                        <v-chip
                          size="x-small"
                          variant="tonal"
                          :color="batchStateColor(batch.state)"
                          :prepend-icon="batchStateIcon(batch.state)"
                        >
                          {{ batchStateLabel(batch) }}
                          <v-tooltip
                            v-if="batch.state === 'incomplete' && batch.part_numbers.length"
                            activator="parent"
                            location="top"
                          >
                            Found parts: {{ batch.part_numbers.join(', ') }} (waiting for missing
                            parts)
                          </v-tooltip>
                        </v-chip>
                        <v-btn
                          v-if="batch.state === 'completed'"
                          variant="tonal"
                          color="warning"
                          size="x-small"
                          prepend-icon="mdi-backup-restore"
                          :disabled="status?.running"
                          :aria-label="`Clear synced status for ${batch.batch_id}`"
                          :data-testid="`reset-batch-btn-${acc.name}-${batch.batch_id}`"
                          @click="openResetBatchDialog(acc, batch.batch_id)"
                        >
                          Reset
                          <v-tooltip activator="parent" location="top">
                            Clear Synced flag so this batch runs again on the next sync
                          </v-tooltip>
                        </v-btn>
                      </div>
                    </div>
                  </div>
                  <div v-else class="text-caption text-medium-emphasis">
                    No Takeout zip batches found in
                    <code class="mono-code">/{{ acc.drive_folder }}</code>.
                  </div>
                </div>
              </template>
            </div>

            <div
              v-if="driveStatuses[acc.id]"
              class="text-caption text-medium-emphasis mt-3 pt-2 border-t"
            >
              Checked {{ formatDateTime(driveStatuses[acc.id].checked_at) }}
            </div>
          </div>

          <v-divider />

          <!-- Card Footer Actions -->
          <div class="px-4 px-sm-5 py-3 d-flex flex-wrap align-center justify-space-between ga-2">
            <div class="d-flex flex-wrap align-center ga-2">
              <v-btn
                variant="tonal"
                color="secondary"
                size="small"
                prepend-icon="mdi-flask-outline"
                :disabled="status?.running"
                :aria-label="`Dry-run ${acc.name}`"
                :data-testid="`dry-run-account-${acc.name}`"
                @click="triggerSync({ dryRun: true, account: acc.name })"
              >
                Dry-Run
              </v-btn>
              <v-btn
                :variant="acc.status === 'needs_reauth' || acc.needs_scope_upgrade ? 'tonal' : 'text'"
                :color="acc.status === 'needs_reauth' || acc.needs_scope_upgrade ? 'warning' : 'primary'"
                size="small"
                prepend-icon="mdi-link-variant"
                :disabled="!status?.config.oauth_configured"
                :aria-label="`Reconnect ${acc.name}`"
                :data-testid="`reconnect-account-${acc.name}`"
                @click="onReconnect(acc)"
              >
                Reconnect
              </v-btn>
            </div>

            <v-btn
              variant="text"
              color="error"
              size="small"
              prepend-icon="mdi-delete-outline"
              :aria-label="`Remove ${acc.name}`"
              :data-testid="`delete-account-${acc.name}`"
              @click="openDeleteDialog(acc)"
            >
              Remove
            </v-btn>
          </div>
        </v-card>
      </v-col>
    </v-row>

    <!-- Connect a Google Account Dialog -->
    <AppDialog
      v-model="connectDialogOpen"
      title="Connect a Google Account"
      :max-width="480"
      close-label="Cancel"
      close-aria-label="Close connect account dialog"
      test-id="connect-account-dialog"
      close-icon-test-id="close-connect-dialog-icon-btn"
    >
      <div class="text-body-2 text-medium-emphasis mb-4">
        Authorize read or manage access to a Google Drive account via OAuth 2.0. Refresh tokens are
        stored locally in <code class="mono-code">/data/sync.db</code>.
      </div>

      <v-form
        ref="connectFormRef"
        id="connect-account-form"
        novalidate
        validate-on="blur lazy"
        @submit.prevent="onConnect"
      >
        <v-text-field
          v-model="newName"
          label="Account Label"
          placeholder="alice"
          hint="Short identifier used in logs and /staging (e.g., alice, bob)"
          persistent-hint
          :rules="accountLabelRules"
          required
          autofocus
          class="mb-4"
          data-testid="account-name-input"
        />
        <v-text-field
          v-model="newFolder"
          label="Google Drive Takeout Folder"
          hint="Default Google Takeout folder is Takeout"
          persistent-hint
          :rules="takeoutFolderRules"
          required
          data-testid="account-folder-input"
        />
      </v-form>

      <div
        v-if="status?.config.oauth_redirect_uri"
        class="border rounded-lg pa-3 mt-4 d-flex flex-wrap align-center justify-space-between ga-2"
      >
        <div class="min-w-0">
          <div class="text-caption text-medium-emphasis">Authorized Redirect URI</div>
          <code
            class="mono-code text-caption"
            style="overflow-wrap: anywhere; word-break: break-word"
          >
            {{ status.config.oauth_redirect_uri }}
          </code>
        </div>
        <v-btn
          variant="tonal"
          size="x-small"
          prepend-icon="mdi-content-copy"
          data-testid="dialog-copy-redirect-btn"
          @click="copyRedirectUri"
        >
          Copy
        </v-btn>
      </div>

      <template #actions>
        <v-btn
          type="submit"
          form="connect-account-form"
          variant="flat"
          color="primary"
          prepend-icon="mdi-plus-circle-outline"
          :loading="connecting"
          :disabled="!status?.config.oauth_configured"
          data-testid="connect-account-btn"
        >
          Connect Google
        </v-btn>
      </template>
    </AppDialog>

    <!-- Confirm Reset Synced Batches Dialog -->
    <AppDialog
      v-model="resetBatchDialogOpen"
      :title="
        pendingResetBatch?.batchId
          ? 'Clear synced status for batch?'
          : `Clear synced status for '${pendingResetBatch?.account.name ?? ''}'?`
      "
      :max-width="460"
      close-label="Cancel"
      close-aria-label="Close clear synced status dialog"
      test-id="reset-batches-dialog"
      close-icon-test-id="close-reset-batches-icon-btn"
      body-class="text-body-2 text-medium-emphasis"
    >
      <p class="mb-3">
        <template v-if="pendingResetBatch?.batchId">
          This removes the completed record for
          <code class="mono-code">{{ pendingResetBatch.batchId }}</code> from
          <code class="mono-code">processed_batches</code> in
          <code class="mono-code">/data/sync.db</code>.
        </template>
        <template v-else>
          This removes all completed batch records for
          <strong>{{ pendingResetBatch?.account.name }}</strong> from
          <code class="mono-code">processed_batches</code> in
          <code class="mono-code">/data/sync.db</code>.
        </template>
      </p>
      <p class="mb-0">
        No sync will be started automatically. The export will be eligible to run on your next
        Dry-Run, Live Sync, or scheduled run. Existing files in
        <code class="mono-code">/photos</code> and purge decisions stay intact, and matching zips
        already in <code class="mono-code">/staging</code> will be reused without re-downloading.
      </p>
      <template #actions>
        <v-btn
          variant="flat"
          color="warning"
          prepend-icon="mdi-backup-restore"
          :loading="resettingBatches"
          data-testid="confirm-reset-batches-btn"
          @click="confirmResetBatches"
        >
          Clear Synced Flag
        </v-btn>
      </template>
    </AppDialog>

    <!-- Confirm Delete Account Dialog -->
    <AppDialog
      v-model="deleteDialogOpen"
      :title="`Remove '${pendingDelete?.name ?? ''}'?`"
      :max-width="440"
      close-label="Cancel"
      close-aria-label="Close remove account dialog"
      test-id="delete-account-dialog"
      close-icon-test-id="close-delete-account-icon-btn"
      body-class="text-body-2 text-medium-emphasis"
    >
      This removes the OAuth credentials from <code class="mono-code">/data/sync.db</code>.
      All previously imported photos in <code class="mono-code">/photos</code> and deduplication
      records remain untouched.
      <template #actions>
        <v-btn variant="flat" color="error" @click="confirmDelete">Remove</v-btn>
      </template>
    </AppDialog>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import AppDialog from '../components/AppDialog.vue'
import {
  api,
  formatBytes,
  formatDateTime,
  type AccountDriveStatus,
  type AccountItem,
  type DriveBatchInfo,
} from '../api/client'
import { useAppState } from '../composables/useAppState'
import { useNotifications } from '../composables/useNotifications'

const { status, accounts, loadAccounts, refreshAll, triggerSync } = useAppState()
const { notify } = useNotifications()

const connectDialogOpen = ref(false)
const connectFormRef = ref<{
  validate: () => Promise<{ valid: boolean }>
  resetValidation: () => void
} | null>(null)
const newName = ref('')
const newFolder = ref('Takeout')
const connecting = ref(false)
const folderDrafts = reactive<Record<number, string>>({})

const accountLabelRules = [
  (v: string) => Boolean(v && v.trim()) || 'Account label is required.',
  (v: string) =>
    !v ||
    (!v.includes('/') && !v.includes('\\') && !v.includes('..')) ||
    'Account label cannot contain /, \\, or "..".',
]

const takeoutFolderRules = [
  (v: string) => Boolean(v && v.trim()) || 'Google Drive Takeout folder is required.',
  (v: string) => !v || !v.includes('..') || 'Folder path cannot contain "..".',
]

const deleteDialogOpen = ref(false)
const pendingDelete = ref<AccountItem | null>(null)
const resetBatchDialogOpen = ref(false)
const pendingResetBatch = ref<{ account: AccountItem; batchId: string | null } | null>(null)
const resettingBatches = ref(false)
const driveStatuses = reactive<Record<number, AccountDriveStatus>>({})
const checkingAllDrive = ref(false)
const checkingAccountDrive = reactive<Record<number, boolean>>({})

const enabledAccountsCount = computed(() => accounts.value.filter((a) => a.enabled).length)
const staleThresholdDays = computed(() => status.value?.config.stale_export_alert_days ?? 40)
const staleAccounts = computed(() => accounts.value.filter((a) => Boolean(a.stale_export)))
const scopeUpgradeAccounts = computed(() =>
  accounts.value.filter((a) => Boolean(a.needs_scope_upgrade)),
)

function openConnectDialog(): void {
  newName.value = ''
  newFolder.value = 'Takeout'
  connectDialogOpen.value = true
  void nextTick(() => {
    connectFormRef.value?.resetValidation()
  })
}

function formatShortDate(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleDateString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
  })
}

function staleTooltip(acc: AccountItem): string {
  const days = acc.days_since_export ?? staleThresholdDays.value
  if (acc.last_export_at) {
    return `No new Takeout export processed in ${days} days (threshold: ${staleThresholdDays.value} days). Check or renew your Google Takeout schedule.`
  }
  return `No Takeout export has been processed since connecting ${days} days ago (threshold: ${staleThresholdDays.value} days).`
}

function quotaColor(quotaStatus: string): string {
  if (quotaStatus === 'critical') return 'error'
  if (quotaStatus === 'warning') return 'warning'
  if (quotaStatus === 'ok') return 'success'
  if (quotaStatus === 'unlimited') return 'info'
  return 'secondary'
}

function batchStateColor(state: string): string {
  if (state === 'ready') return 'primary'
  if (state === 'settling') return 'info'
  if (state === 'incomplete') return 'warning'
  if (state === 'completed') return 'success'
  return 'secondary'
}

function batchStateIcon(state: string): string {
  if (state === 'ready') return 'mdi-cloud-download-outline'
  if (state === 'settling') return 'mdi-timer-sand'
  if (state === 'incomplete') return 'mdi-alert-outline'
  if (state === 'completed') return 'mdi-check-circle-outline'
  return 'mdi-help-circle-outline'
}

function batchStateLabel(batch: DriveBatchInfo): string {
  if (batch.state === 'ready') return 'Ready'
  if (batch.state === 'settling') {
    const secs = batch.settle_remaining_seconds
    if (secs != null && secs > 0) {
      const mins = Math.ceil(secs / 60)
      return secs >= 60 ? `Settling (${mins}m left)` : `Settling (${secs}s left)`
    }
    return 'Settling'
  }
  if (batch.state === 'incomplete') return 'Incomplete'
  if (batch.state === 'completed') return 'Synced'
  return batch.state
}

function applyDriveStatusMap(statuses: Record<string, AccountDriveStatus>): void {
  for (const key of Object.keys(driveStatuses)) {
    delete driveStatuses[Number(key)]
  }
  for (const [idStr, item] of Object.entries(statuses)) {
    const numId = Number(idStr)
    if (!Number.isNaN(numId)) {
      driveStatuses[numId] = item
    }
  }
}

async function loadCachedDriveStatuses(): Promise<void> {
  try {
    const res = await api.getAccountsDriveStatus()
    applyDriveStatusMap(res.statuses)
  } catch {
    // non-fatal on initial load
  }
}

async function checkAllDrive(): Promise<void> {
  checkingAllDrive.value = true
  try {
    const res = await api.refreshAllAccountsDriveStatus(false)
    applyDriveStatusMap(res.statuses)
    await loadAccounts()
    notify('Updated Google Drive quota & pending exports', 'success')
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to check Google Drive', 'error')
  } finally {
    checkingAllDrive.value = false
  }
}

async function checkSingleDrive(acc: AccountItem): Promise<void> {
  checkingAccountDrive[acc.id] = true
  try {
    const res = await api.refreshAccountDriveStatus(acc.id)
    driveStatuses[acc.id] = res.status
    await loadAccounts()
    if (res.status.ok) {
      notify(`Updated Google Drive status for '${acc.name}'`, 'success')
    } else {
      notify(res.status.error || `Drive check failed for '${acc.name}'`, 'warning')
    }
  } catch (err) {
    notify(err instanceof Error ? err.message : `Failed to check Drive for '${acc.name}'`, 'error')
  } finally {
    checkingAccountDrive[acc.id] = false
  }
}

onMounted(() => {
  void loadCachedDriveStatuses()
})

watch(
  accounts,
  (list) => {
    for (const acc of list) {
      folderDrafts[acc.id] = acc.drive_folder
    }
  },
  { immediate: true },
)

async function copyRedirectUri(): Promise<void> {
  const uri = status.value?.config.oauth_redirect_uri
  if (!uri) return
  try {
    await navigator.clipboard.writeText(uri)
    notify('Copied Authorized Redirect URI to clipboard', 'success')
  } catch {
    notify(uri, 'info')
  }
}

async function onConnect(): Promise<void> {
  const result = await connectFormRef.value?.validate()
  if (result && !result.valid) return
  const trimmedName = newName.value.trim()
  const trimmedFolder = newFolder.value.trim()
  if (!trimmedName || !trimmedFolder) return
  connecting.value = true
  try {
    const res = await api.startOAuth({
      name: trimmedName,
      drive_folder: trimmedFolder,
    })
    window.location.href = res.auth_url
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to start Google OAuth', 'error')
  } finally {
    connecting.value = false
  }
}

async function onReconnect(acc: AccountItem): Promise<void> {
  try {
    const res = await api.startOAuth({
      name: acc.name,
      drive_folder: acc.drive_folder,
      reconnect_account_id: acc.id,
    })
    window.location.href = res.auth_url
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to start reconnect flow', 'error')
  }
}

async function saveFolder(acc: AccountItem): Promise<void> {
  const draft = (folderDrafts[acc.id] || '').trim() || 'Takeout'
  try {
    await api.patchAccount(acc.id, { drive_folder: draft })
    delete driveStatuses[acc.id]
    notify(`Updated Drive folder for '${acc.name}'`, 'success')
    await loadAccounts()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to update folder', 'error')
  }
}

async function toggleEnabled(acc: AccountItem, enabled: boolean): Promise<void> {
  try {
    await api.patchAccount(acc.id, { enabled })
    await loadAccounts()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to update account state', 'error')
  }
}

function openResetBatchDialog(acc: AccountItem, batchId: string | null): void {
  pendingResetBatch.value = { account: acc, batchId }
  resetBatchDialogOpen.value = true
}

async function confirmResetBatches(): Promise<void> {
  const target = pendingResetBatch.value
  if (!target) return
  resettingBatches.value = true
  try {
    const res = await api.resetAccountBatches(target.account.id, target.batchId)
    resetBatchDialogOpen.value = false
    if (res.drive_status) {
      driveStatuses[target.account.id] = res.drive_status
    } else {
      const existing = driveStatuses[target.account.id]
      if (existing && existing.ok && Array.isArray(existing.batches)) {
        const updatedBatches = existing.batches.map((b) =>
          b.state === 'completed' && (!target.batchId || b.batch_id === target.batchId)
            ? { ...b, state: 'ready', settle_remaining_seconds: null }
            : b,
        )
        const pendingBatches = updatedBatches.filter((b) => b.state !== 'completed')
        driveStatuses[target.account.id] = {
          ...existing,
          batches: updatedBatches,
          summary: {
            pending_batches: pendingBatches.length,
            pending_bytes: pendingBatches.reduce((sum, b) => sum + Math.max(0, b.total_bytes), 0),
            ready_batches: updatedBatches.filter((b) => b.state === 'ready').length,
            settling_batches: updatedBatches.filter((b) => b.state === 'settling').length,
            incomplete_batches: updatedBatches.filter((b) => b.state === 'incomplete').length,
            completed_batches: updatedBatches.filter((b) => b.state === 'completed').length,
          },
        }
      }
    }
    await loadAccounts()
    if (target.batchId) {
      notify(
        `Cleared synced flag for '${target.batchId}' — ready for next sync`,
        'success',
      )
    } else {
      notify(
        `Cleared ${res.cleared_count} synced batch ${res.cleared_count === 1 ? 'flag' : 'flags'} for '${target.account.name}' — ready for next sync`,
        'success',
      )
    }
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to clear synced batch status', 'error')
  } finally {
    resettingBatches.value = false
  }
}

function openDeleteDialog(acc: AccountItem): void {
  pendingDelete.value = acc
  deleteDialogOpen.value = true
}

async function confirmDelete(): Promise<void> {
  const acc = pendingDelete.value
  if (!acc) return
  deleteDialogOpen.value = false
  try {
    await api.deleteAccount(acc.id)
    notify(`Removed account '${acc.name}'`, 'success')
    await refreshAll()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to remove account', 'error')
  }
}
</script>
