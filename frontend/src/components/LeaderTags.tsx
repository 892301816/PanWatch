import type { CandidateLeaderTag } from '@panwatch/api'
import './leader-tags.css'

export default function LeaderTags({
  tags,
  className = '',
}: {
  tags?: CandidateLeaderTag[]
  className?: string
}) {
  if (!tags?.length) return null
  return (
    <span className={`cd-leader-tags ${className}`.trim()} aria-label="龙头标签">
      {tags.map(tag => (
        <span
          key={tag.kind}
          className={`cd-leader-tag is-${tag.kind}`}
          title={`题材版图龙头标签：${tag.label}`}
        >
          {tag.label}
        </span>
      ))}
    </span>
  )
}
