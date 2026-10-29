export default  {
      title: 'Feature Flags',
      description: 'Manage platform feature flags and enabled states',
      flagCount: 'Flag count',
      warningCount: 'Warnings',
      rollback: 'Rollback action',
      name: 'Flag',
      descriptionLabel: 'Description',
      riskLevel: 'Risk level',
      fallbackBehavior: 'Fallback behavior',
      enabled: 'Enabled',
      on: 'On',
      off: 'Off',
      loadFailed: 'Failed to load feature flags',
      updateFailed: 'Failed to update feature flag',
      poolGovernanceGroup: 'Pool governance',
      poolGovernanceGroupDesc: 'Controls the progressive rollout stages of tool pool governance',
      businessGroup: 'Business Flags',
      challengeNeedsChannel:
        'Challenge verification requires at least one channel (email or phone) enabled',
      distributionGroup: 'Feature Flags',
      distributionGroupDesc:
        'Centrally manage feature toggles; newly added feature switches are consolidated into this list',
      otherGroup: 'Other orchestration flags',
      priorityHint:
        'Priority: Block all > Block sensitive > Observe only (higher priority overrides lower)',
      riskLevels: {
        high: 'High',
        medium: 'Medium',
        low: 'Low',
        unknown: 'Unknown',
      },
      flagNames: {
        ENABLE_ORCHESTRATOR: 'Orchestration master switch',
        ENABLE_TOOL_POOL_RETRIEVAL: 'Tool mounting master switch',
        ENABLE_MULTI_AGENT_EXECUTION: 'Allow multi-agent planning',
        ENABLE_ROUTING_LOGS: 'Detailed routing logs',
        ENABLE_POOL_GOVERNANCE_OBSERVE_ONLY: 'Pool governance - Observe only',
        ENABLE_POOL_GOVERNANCE_BLOCK_SENSITIVE: 'Pool governance - Block sensitive',
        ENABLE_POOL_GOVERNANCE_BLOCK_ALL: 'Pool governance - Block all',
        ENABLE_DISTRIBUTION: 'Distribution system',
        AUTH_EMAIL_ENABLED: 'Email login/registration channel',
        AUTH_PHONE_ENABLED: 'Phone login/registration channel',
        AUTH_REQUIRE_PHONE_AT_REGISTER: 'Require phone at registration',
        AUTH_LOGIN_CHALLENGE_ENABLED: 'New-IP login verification',
      },
      flagDesc: {
        ENABLE_ORCHESTRATOR:
          'When off, every conversation returns a direct answer: no Agent, tools, multi-agent or evolved App reuse',
        ENABLE_TOOL_POOL_RETRIEVAL:
          'When off, no Agent mounts any tool and can only answer in plain text',
        ENABLE_MULTI_AGENT_EXECUTION:
          'Allow Conductor to plan parallel/sequential sub-agents; when off it plans single-agent only (no post-decision override)',
        ENABLE_ROUTING_LOGS:
          'Collect detailed routing logs and discrete events (troubleshooting/observability); does not affect task episodes or evolution',
        ENABLE_POOL_GOVERNANCE_OBSERVE_ONLY:
          'Stage 1: pool governance gate observes only without blocking (default enabled)',
        ENABLE_POOL_GOVERNANCE_BLOCK_SENSITIVE:
          'Stage 2: pool governance gate blocks sensitive/dangerous tools only',
        ENABLE_POOL_GOVERNANCE_BLOCK_ALL:
          'Stage 3: pool governance gate enforces full policy filtering',
        ENABLE_DISTRIBUTION:
          'When enabled, invite code is required at registration and first-level commissions settle; when disabled, invite code is optional and no new commissions are generated',
        AUTH_EMAIL_ENABLED:
          'Enables email+password login, email code login/registration/forgot-password/rebinding and challenge verification',
        AUTH_PHONE_ENABLED:
          'Enables phone+code login, phone code registration/binding and challenge verification',
        AUTH_REQUIRE_PHONE_AT_REGISTER:
          'Registration (direct or email-code) requires a phone number verified by registration SMS code; enable the phone channel first',
        AUTH_LOGIN_CHALLENGE_ENABLED:
          'Requires email or phone verification on new-IP login; accounts without a verified channel pass through and log a security event',
      },
      enableEffect: {
        ENABLE_ORCHESTRATOR:
          'All entry points are decided by Conductor, assigning Agent, tools, model and reasoning effort per task',
        ENABLE_TOOL_POOL_RETRIEVAL:
          'Retrieve and mount a governed tool set per task',
        ENABLE_MULTI_AGENT_EXECUTION:
          'Conductor may plan multiple sub-agents/subtasks',
        ENABLE_ROUTING_LOGS:
          'Generate detailed routing logs recording agent hits, tool hits, cost and fallback info for observability',
        ENABLE_POOL_GOVERNANCE_OBSERVE_ONLY:
          'Pool governance gate enters observe mode, logs tool calls without blocking, for governance data collection',
        ENABLE_POOL_GOVERNANCE_BLOCK_SENSITIVE:
          'Pool governance gate blocks tools marked as sensitive/dangerous, preventing high-risk tool invocation',
        ENABLE_POOL_GOVERNANCE_BLOCK_ALL:
          'Pool governance gate enforces full policy filtering, all tools must pass governance policy to be invoked',
        ENABLE_DISTRIBUTION:
          'New registrations must fill in an invite code; first-level commissions settle to the inviter on subordinate recharge/purchase',
        AUTH_EMAIL_ENABLED:
          'Login page shows "email code" method; registration page shows "email code registration"',
        AUTH_PHONE_ENABLED:
          'Login page shows "phone code" method; registration page shows "phone code registration"; security settings support phone binding',
        AUTH_REQUIRE_PHONE_AT_REGISTER:
          'Registration requires a phone number plus registration SMS code; requests without it are rejected',
        AUTH_LOGIN_CHALLENGE_ENABLED:
          'On new-IP login, sends a code via enabled and verified channels (email/phone); choose first when both are enabled',
      },
      disableEffect: {
        ENABLE_ORCHESTRATOR:
          'All conversations fall back to direct answers; no Agent/tools/multi-agent/evolved App reuse',
        ENABLE_TOOL_POOL_RETRIEVAL:
          'No Agent mounts any tool; plain-text answers only (high risk)',
        ENABLE_MULTI_AGENT_EXECUTION:
          'Conductor plans single-agent only; no multi-subtask plans',
        ENABLE_ROUTING_LOGS:
          'Stop auto-creating routing logs and discrete events; caller-provided logs still finalize',
        ENABLE_POOL_GOVERNANCE_OBSERVE_ONLY:
          'Pool governance gate fully disabled, no longer observes or blocks any tool calls',
        ENABLE_POOL_GOVERNANCE_BLOCK_SENSITIVE:
          'Pool governance gate no longer blocks sensitive tools, only observes (if observe mode is enabled)',
        ENABLE_POOL_GOVERNANCE_BLOCK_ALL:
          'Pool governance gate no longer enforces full policy, falls back to sensitive blocking or observe mode',
        ENABLE_DISTRIBUTION:
          'Invite code becomes optional at registration; existing commission records are kept',
        AUTH_EMAIL_ENABLED:
          'Email verification codes are no longer used for login/registration/challenge; existing email still works for password login',
        AUTH_PHONE_ENABLED:
          'Phone verification codes are no longer used for login/registration/binding; bound phone still works as a password-login identifier',
        AUTH_REQUIRE_PHONE_AT_REGISTER:
          'Registration no longer requires a phone number (direct and email-code channels stay available)',
        AUTH_LOGIN_CHALLENGE_ENABLED:
          'New-IP login no longer requires secondary verification and passes through',
      },
      confirm: {
        enableTitle: 'Confirm Enable: {name}',
        disableTitle: 'Confirm Disable: {name}',
        riskLabel: 'Risk Level',
        actionLabel: 'Action',
        enableAction: 'Enable',
        disableAction: 'Disable',
        effectLabel: 'Impact',
        fallbackLabel: 'Fallback Strategy',
        enableTip: 'Enabling will perform the following behavior:',
        disableTip: 'Disabling will have the following impact:',
        cancel: 'Cancel',
        confirm: 'Confirm',
        confirmEnable: 'Confirm Enable',
        confirmDisable: 'Confirm Disable',
      },
      fallback: {
        direct_answer: 'Direct answer',
        skip_tool_subset: 'No tools mounted',
        single_agent_plan: 'Single-agent plan only',
        skip_routing_log_payload: 'Skip routing logs',
        observe_only: 'Observe only, no blocking',
        no_commission: 'No commission settlement',
        disabled: 'Disabled',
        block: 'Block',
      },
    }
