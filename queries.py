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

THREADS = """\
query Threads(
  $first: Int
  $after: String
  $filters: ThreadsFilter
  $sortBy: ThreadsSort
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
        labels { labelType { id } }
        createdAt { iso8601 }
        updatedAt { iso8601 }
      }
    }
    pageInfo { hasNextPage endCursor }
  }
}
"""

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
