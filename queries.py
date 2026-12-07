"""The GraphQL queries the connector sends to Plain."""

MY_WORKSPACE = """\
query {
  myWorkspace {
    id
  }
}
"""

MY_PERMISSIONS = """\
query {
  myPermissions {
    permissions
  }
}
"""

USERS = """\
query Users($first: Int, $after: String) {
  users(first: $first, after: $after) {
    edges {
      node {
        id
        isDeleted
        email
        createdAt {
          iso8601
        }
        updatedAt {
          iso8601
        }
      }
    }
    pageInfo {
      hasNextPage
      endCursor
    }
  }
}
"""

ACCOUNTS = """\
query Accounts($first: Int, $after: String, $filters: AccountsFilter) {
  accounts(first: $first, after: $after, filters: $filters) {
    edges {
      node {
        id
        externalId
        name
        primaryDomain
        tier {
          id
        }
        createdAt {
          iso8601
        }
        updatedAt {
          iso8601
        }
      }
    }
    pageInfo {
      hasNextPage
      endCursor
    }
  }
}
"""

CUSTOMERS = """\
query Customers($first: Int, $after: String, $filters: CustomersFilter) {
  customers(first: $first, after: $after, filters: $filters) {
    edges {
      node {
        id
        externalId
        email {
          email
        }
        markedAsSpamAt {
          iso8601
        }
        createdAt {
          iso8601
        }
        updatedAt {
          iso8601
        }
      }
    }
    pageInfo {
      hasNextPage
      endCursor
    }
  }
}
"""

_TIMELINE_ENTRY_FIELDS = """\
fragment TimelineEntryFields on TimelineEntry {
  id
  threadId
  customerId
  timestamp { iso8601 }
  actor {
    __typename
    ... on UserActor { userId }
    ... on CustomerActor { customerId }
    ... on DeletedCustomerActor { customerId }
    ... on MachineUserActor { machineUserId }
    ... on SystemActor { systemId }
  }
  entry {
    __typename
    ... on NoteEntry {
      noteId
      text
      isEdited
      editedAt { iso8601 }
      attachments { id }
    }
    ... on ChatEntry {
      chatId
      chatText: text
      customerReadAt { iso8601 }
      attachments { id }
    }
    ... on EmailEntry {
      emailId
      subject
      textContent
      hasMoreTextContent
      from { ...EmailParticipantFields }
      to { ...EmailParticipantFields }
      additionalRecipients { ...EmailParticipantFields }
      authenticity
      category
      isStartOfThread
      sendStatus
      sentAt { iso8601 }
      receivedAt { iso8601 }
      attachments { id }
    }
    ... on SlackMessageEntry {
      text
      slackMessageLink
      slackWebMessageLink
      lastEditedOnSlackAt { iso8601 }
      deletedOnSlackAt { iso8601 }
      attachments { id }
    }
    ... on SlackReplyEntry {
      text
      slackMessageLink
      slackWebMessageLink
      lastEditedOnSlackAt { iso8601 }
      deletedOnSlackAt { iso8601 }
      attachments { id }
    }
    ... on MSTeamsMessageEntry {
      msTeamsMessageId
      text
      msTeamsMessageLink
      lastEditedOnMsTeamsAt { iso8601 }
      deletedOnMsTeamsAt { iso8601 }
      attachments { id }
    }
    ... on DiscordMessageEntry {
      discordMessageId
      markdownContent
      discordMessageLink
      lastEditedOnDiscordAt { iso8601 }
      deletedOnDiscordAt { iso8601 }
      attachments { id }
    }
    ... on HelpCenterAiConversationMessageEntry {
      helpCenterId
      helpCenterAiConversationId
      messageId
      markdown
    }
    ... on MergedThreadMessageEntry {
      threadLinkId
      childThreadDetails { id ref }
      childTimelineEntry { id }
    }
    ... on CustomEntry {
      externalId
      type
      title
      components { ...ComponentFields }
      attachments { id }
    }
    ... on ThreadEventEntry {
      timelineEventId
      externalId
      title
      isCollapsed
      components { ...ComponentFields }
    }
    ... on CustomerEventEntry {
      timelineEventId
      externalId
      title
      isCollapsed
      components { ...ComponentFields }
    }
    ... on ThreadStatusTransitionedEntry {
      previousStatus
      previousStatusDetail { __typename }
      nextStatus
      nextStatusDetail { __typename }
    }
    ... on ThreadPriorityChangedEntry {
      previousPriority
      nextPriority
    }
    ... on ThreadAssignmentTransitionedEntry {
      previousAssignee { ...AssigneeFields }
      nextAssignee { ...AssigneeFields }
    }
    ... on ThreadAdditionalAssigneesTransitionedEntry {
      previousAssignees { ...AssigneeFields }
      nextAssignees { ...AssigneeFields }
    }
    ... on ThreadLabelsChangedEntry {
      previousLabels { labelType { id } }
      nextLabels { labelType { id } }
    }
    ... on ThreadServiceLevelAgreementPolicyChangedEntry {
      previousServiceLevelAgreementPolicy { id name }
      nextServiceLevelAgreementPolicy { id name }
    }
    ... on ServiceLevelAgreementStatusTransitionedEntry {
      slaPreviousStatus: previousStatus
      slaNextStatus: nextStatus
      serviceLevelAgreement { __typename id }
    }
    ... on ThreadDiscussionEntry {
      threadDiscussionId
      discussionType
      slackChannelName
      slackMessageLink
      emailRecipients
    }
    ... on ThreadDiscussionMessageEntry {
      threadDiscussionId
      threadDiscussionMessageId
      discussionType
      discussionMessageType: type
      text
      slackMessageLink
      lastEditedOnSlackAt { iso8601 }
      deletedOnSlackAt { iso8601 }
      attachments { id }
    }
    ... on ThreadDiscussionResolvedEntry {
      threadDiscussionId
      discussionType
      resolvedAt { iso8601 }
    }
    ... on ThreadLinkCreatedEntry {
      threadLink { ...ThreadLinkFields }
    }
    ... on ThreadLinkUpdatedEntry {
      previousThreadLink { ...ThreadLinkFields }
      threadLink { ...ThreadLinkFields }
    }
    ... on ThreadLinkDeletedEntry {
      threadLink { ...ThreadLinkFields }
    }
    ... on ThreadLinkTargetCreatedEntry {
      threadLink { ...ThreadLinkFields }
      sourceThread { id ref }
    }
    ... on ThreadLinkTargetDeletedEntry {
      threadLink { ...ThreadLinkFields }
      sourceThread { id ref }
    }
    ... on LinearIssueThreadLinkStateTransitionedEntry {
      linearIssueId
      previousLinearStateId
      nextLinearStateId
    }
    ... on CustomerSurveyRequestedEntry {
      customerSurveyId
      surveyResponseId
    }
  }
}

fragment EmailParticipantFields on EmailParticipant {
  name
  email
}

fragment AssigneeFields on ThreadAssignee {
  __typename
  ... on User { id }
  ... on MachineUser { id }
  ... on System { id }
}

fragment ThreadLinkFields on ThreadLink {
  id
  sourceType
  sourceId
  status
}

fragment ComponentFields on EventComponent {
  __typename
  ...ComponentContentFields
  ... on ComponentRow {
    rowMainContent { __typename ...ComponentContentFields }
    rowAsideContent { __typename ...ComponentContentFields }
  }
  ... on ComponentContainer {
    containerContent { __typename ...ComponentContentFields }
  }
}

fragment ComponentContentFields on ComponentRowContent {
  ... on ComponentText { text }
  ... on ComponentPlainText { plainText }
  ... on ComponentBadge { badgeLabel }
  ... on ComponentLinkButton { linkButtonLabel linkButtonUrl }
  ... on ComponentCopyButton { copyButtonValue }
  ... on ComponentDateTime { dateTimeIso8601 { iso8601 } }
}
"""

THREADS = (
    """\
query Threads(
  $first: Int
  $after: String
  $filters: ThreadsFilter
  $sortBy: ThreadsSort
  $timelineFilters: ThreadTimelineEntriesFilter
) {
  threads(first: $first, after: $after, filters: $filters, sortBy: $sortBy) {
    edges {
      node {
        id
        ref
        externalId
        title
        status
        statusChangedAt { iso8601 }
        priority
        channel
        customer { id }
        account { id }
        tier { id }
        assignedTo {
          __typename
          ... on User { id }
          ... on MachineUser { id }
          ... on System { id }
        }
        assignedAt { iso8601 }
        agentStatus
        firstInboundMessageInfo { timestamp { iso8601 } }
        firstOutboundMessageInfo { timestamp { iso8601 } }
        lastInboundMessageInfo { timestamp { iso8601 } }
        lastOutboundMessageInfo { timestamp { iso8601 } }
        serviceLevelAgreementStatusSummary {
          firstResponseTime { __typename }
          nextResponseTime { __typename }
          firstResolutionTime { __typename }
          totalResolutionTime { __typename }
        }
        surveyResponse { rating sentiment comment respondedAt { iso8601 } }
        labels { id labelType { id name } createdAt { iso8601 } }
        createdAt { iso8601 }
        updatedAt { iso8601 }
        timelineEntries(first: 50, filters: $timelineFilters) {
          edges { node { ...TimelineEntryFields } }
          pageInfo { hasNextPage endCursor }
        }
      }
    }
    pageInfo { hasNextPage endCursor }
  }
}
"""
    + _TIMELINE_ENTRY_FIELDS
)

THREAD_TIMELINE = (
    """\
query ThreadTimeline(
  $threadId: ID!
  $first: Int
  $after: String
  $filters: ThreadTimelineEntriesFilter
) {
  thread(threadId: $threadId) {
    timelineEntries(first: $first, after: $after, filters: $filters) {
      edges { node { ...TimelineEntryFields } }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""
    + _TIMELINE_ENTRY_FIELDS
)

DELETED_THREADS = """\
query DeletedThreads($first: Int, $after: String, $filters: DeletedThreadsFilter) {
  deletedThreads(first: $first, after: $after, filters: $filters) {
    edges {
      node {
        threadId
      }
    }
    pageInfo {
      hasNextPage
      endCursor
    }
  }
}
"""

DELETED_CUSTOMERS = """\
query DeletedCustomers(
  $first: Int
  $after: String
  $filters: DeletedCustomersFilter
) {
  deletedCustomers(first: $first, after: $after, filters: $filters) {
    edges {
      node {
        customerId
      }
    }
    pageInfo {
      hasNextPage
      endCursor
    }
  }
}
"""


DELETED_ACCOUNTS = """\
query DeletedAccounts($first: Int, $after: String) {
  accounts(first: $first, after: $after, filters: {isDeleted: true}) {
    edges { node { id } }
    pageInfo { hasNextPage endCursor }
  }
}
"""

WORKFLOW_EXECUTIONS = """\
query WorkflowExecutions(
  $first: Int
  $after: String
  $filters: WorkflowExecutionsFilter
) {
  workflowExecutionsForWorkspace(first: $first, after: $after, filters: $filters) {
    edges {
      node {
        id
        workflowId
        triggeredBy
        executionStatus
        errorMessage
        startedAt { iso8601 }
        completedAt { iso8601 }
        executionDurationMs
        entityType
        entityId
        manuallyTriggeredBy {
          __typename
          ... on UserActor { userId }
          ... on MachineUserActor { machineUserId }
          ... on SystemActor { systemId }
        }
      }
    }
    pageInfo { hasNextPage endCursor }
  }
}
"""
