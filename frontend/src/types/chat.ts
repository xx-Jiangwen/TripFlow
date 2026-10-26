export interface AgentStep {
  name: string
  desc: string
  doneDesc: string
  status: 'done' | 'active' | 'pending'
  thinking?: string
}

export interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
  agentSteps?: AgentStep[]
}