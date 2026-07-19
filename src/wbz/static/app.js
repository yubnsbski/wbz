const TERMINAL_TASK_STATES = new Set([
  'completed',
  'failed',
  'cancelled',
  'quarantined',
]);

const ATTENTION_TASK_STATES = new Set([
  'waiting_human',
  'failed',
  'quarantined',
]);

const ATTENTION_INVITATION_STATES = new Set([
  'attempting',
  'failed',
]);

const byId = (id) => document.getElementById(id);

function escapeHtml(value) {
  return String(value ?? '').replace(
    /[&<>"']/g,
    (character) => ({
      '&': '&amp;',
      '<': '&lt;',
      '>': '&gt;',
      '"': '&quot;',
      "'": '&#39;',
    })[character],
  );
}

function shortId(value) {
  return escapeHtml(String(value ?? '').slice(0, 12));
}

async function postJson(path, body = {}) {
  const response = await fetch(path, {
    method: 'POST',
    headers: {'content-type': 'application/json'},
    body: JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.error || 'Request failed');
  }
  return data;
}

function showError(error) {
  const notice = byId('notice');
  notice.textContent = error.message || String(error);
  notice.style.display = 'block';
}

function taskActions(task) {
  const controls = [];
  if (task.rollback_available) {
    controls.push(
      `<button class="small danger" data-task-action="rollback" `
      + `data-task="${escapeHtml(task.id)}">Rollback</button>`,
    );
  }
  if (ATTENTION_TASK_STATES.has(task.state)) {
    controls.push(
      `<button class="small" data-task-action="release" `
      + `data-task="${escapeHtml(task.id)}">Release</button>`,
    );
  }
  return controls.length ? `<div class="actions">${controls.join('')}</div>` : '';
}

function renderTasks(tasks) {
  if (!tasks.length) {
    return '<div class="empty">No tasks yet. Submit one bounded goal from the CLI.</div>';
  }
  return tasks.map((task) => `
    <div class="item">
      <div class="row">
        <div class="title">${escapeHtml(task.title)}</div>
        <div class="pill ${escapeHtml(task.state)}">${escapeHtml(task.state)}</div>
      </div>
      <div class="meta">
        task ${shortId(task.id)} · attempt ${escapeHtml(task.attempts)} ·
        risk ${escapeHtml(task.risk)} · model ${escapeHtml(task.adapter || 'not started')}
      </div>
      ${taskActions(task)}
      <details>
        <summary>Evidence and change</summary>
        <div class="meta">
          rollback point: ${task.rollback_available ? 'available' : 'not available'}
        </div>
        <pre>${escapeHtml(task.diff || 'No repository diff recorded.')}</pre>
      </details>
    </div>
  `).join('');
}

function renderGoals(goals) {
  if (!goals.length) {
    return '<div class="empty">No purpose has been recorded.</div>';
  }
  return goals.map((goal) => `
    <div class="item">
      <div class="goal-text">${escapeHtml(goal.statement)}</div>
      <div class="meta">${escapeHtml(goal.repository_path)}</div>
      <div class="actions">
        <button class="small" data-goal="${escapeHtml(goal.id)}"
          data-statement="${escapeHtml(goal.statement)}">Change goal</button>
      </div>
    </div>
  `).join('');
}

function renderCapabilities(capabilities) {
  if (!capabilities.length) {
    return '<div class="empty">Capabilities appear after validated use.</div>';
  }
  return capabilities.map((capability) => `
    <span class="capability" title="${escapeHtml(capability.evidence.join(' · '))}">
      ${escapeHtml(capability.name)}
    </span>
  `).join('');
}

function renderReviewAndRisk(data) {
  const items = [
    ...data.risk_events.map((event) => ({
      title: `risk · ${event.level}`,
      meta: event.code,
      body: event.details,
    })),
    ...data.reviews.map((review) => ({
      title: `review · ${review.decision}`,
      meta: review.provider,
      body: review.payload,
    })),
    ...data.failure_patterns.map((pattern) => ({
      title: `failure · ${pattern.occurrences} occurrences`,
      meta: pattern.id.slice(0, 12),
      body: {
        signature: pattern.signature,
        last_task_id: pattern.last_task_id,
      },
    })),
  ];
  if (!items.length) {
    return '<div class="empty">No review or risk exceptions recorded.</div>';
  }
  return items.slice(0, 16).map((item) => `
    <div class="item">
      <div class="row">
        <div class="title">${escapeHtml(item.title)}</div>
        <div class="meta">${escapeHtml(item.meta)}</div>
      </div>
      <details>
        <summary>Evidence</summary>
        <pre>${escapeHtml(JSON.stringify(item.body, null, 2))}</pre>
      </details>
    </div>
  `).join('');
}

function renderCollaborators(invitations) {
  if (!invitations.length) {
    return '<div class="empty">No consent-gated invitations recorded.</div>';
  }
  return invitations.slice(0, 16).map((invitation) => `
    <div class="item">
      <div class="row">
        <div class="title">@${escapeHtml(invitation.username)}</div>
        <div class="pill ${escapeHtml(invitation.status)}">
          ${escapeHtml(invitation.status)}
        </div>
      </div>
      <div class="meta">
        ${escapeHtml(invitation.repository)} · ${escapeHtml(invitation.permission)} ·
        ${escapeHtml(invitation.updated_at)}
      </div>
      <details>
        <summary>Consent and delivery evidence</summary>
        <pre>${escapeHtml(JSON.stringify({
          consent_evidence: invitation.consent_evidence,
          github_invitation_id: invitation.github_invitation_id,
          error_detail: invitation.error_detail,
        }, null, 2))}</pre>
      </details>
    </div>
  `).join('');
}

function renderAuditEvents(events) {
  if (!events.length) {
    return '<div class="empty">Audit events will appear here.</div>';
  }
  return events.slice(0, 16).map((event) => `
    <div class="item">
      <div class="row">
        <div class="title">${escapeHtml(event.event_type)}</div>
        <div class="meta">${escapeHtml(event.actor)}</div>
      </div>
      <div class="meta">${escapeHtml(event.created_at)}</div>
      <details>
        <summary>Recorded evidence</summary>
        <pre>${escapeHtml(JSON.stringify(event.payload, null, 2))}</pre>
      </details>
    </div>
  `).join('');
}

function renderDashboard(data) {
  const goals = data.goals ?? [];
  const tasks = data.tasks ?? [];
  const capabilities = data.capabilities ?? [];
  const invitations = data.collaborator_invitations ?? [];

  const taskAttention = tasks.filter((task) => ATTENTION_TASK_STATES.has(task.state)).length;
  const invitationAttention = invitations.filter(
    (invitation) => ATTENTION_INVITATION_STATES.has(invitation.status),
  ).length;

  byId('notice').style.display = 'none';
  byId('mode').textContent = data.control_mode;
  byId('goalCount').textContent = goals.length;
  byId('activeCount').textContent = tasks.filter(
    (task) => !TERMINAL_TASK_STATES.has(task.state),
  ).length;
  byId('capabilityCount').textContent = capabilities.length;
  byId('collaboratorCount').textContent = invitations.filter(
    (invitation) => ['invited', 'already_collaborator'].includes(invitation.status),
  ).length;
  byId('attentionCount').textContent = taskAttention + invitationAttention;

  byId('tasks').innerHTML = renderTasks(tasks);
  byId('goals').innerHTML = renderGoals(goals);
  byId('capabilities').innerHTML = renderCapabilities(capabilities);
  byId('reviews').innerHTML = renderReviewAndRisk({
    risk_events: data.risk_events ?? [],
    reviews: data.reviews ?? [],
    failure_patterns: data.failure_patterns ?? [],
  });
  byId('collaborators').innerHTML = renderCollaborators(invitations);
  byId('events').innerHTML = renderAuditEvents(data.events ?? []);
}

async function refresh() {
  const response = await fetch('/api/v1/status', {cache: 'no-store'});
  if (!response.ok) {
    throw new Error('Dashboard status unavailable');
  }
  renderDashboard(await response.json());
}

document.addEventListener('click', async (event) => {
  const button = event.target.closest('button');
  if (!button) {
    return;
  }
  try {
    if (button.dataset.control) {
      await postJson('/api/v1/control', {action: button.dataset.control});
    } else if (button.dataset.taskAction === 'rollback') {
      const confirmed = confirm(
        'Discard this isolated worktree? The source repository will not be changed.',
      );
      if (!confirmed) {
        return;
      }
      await postJson(`/api/v1/tasks/${button.dataset.task}/rollback`);
    } else if (button.dataset.taskAction === 'release') {
      await postJson(`/api/v1/tasks/${button.dataset.task}/release`);
    } else if (button.dataset.goal) {
      const statement = prompt('Update the top-level goal', button.dataset.statement);
      if (statement === null) {
        return;
      }
      await postJson(`/api/v1/goals/${button.dataset.goal}`, {statement});
    }
    await refresh();
  } catch (error) {
    showError(error);
  }
});

refresh().catch(showError);
setInterval(() => refresh().catch(showError), 3000);
