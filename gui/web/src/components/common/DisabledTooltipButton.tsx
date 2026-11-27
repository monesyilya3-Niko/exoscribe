import Tooltip from '@mui/material/Tooltip'
import type { ReactElement } from 'react'

export interface DisabledTooltipButtonProps {
  disabled: boolean
  disabledReason?: string
  children: ReactElement
  placement?: 'top' | 'bottom' | 'left' | 'right' | 'bottom-start' | 'bottom-end' | 'top-start' | 'top-end'
}

/**
 * Disabled button with reason tooltip.
 * MUI Tooltip doesn't trigger on disabled elements, so we wrap in a span.
 *
 * 2026-11-27 修：旧实现在 disabled 时返回「span 包裹的 children」、启用时返回
 * children 本身——同一位置上返回了**不同的元素类型**，React 认为组件换了，
 * 于是按钮被卸载重挂载。后果：
 *   1. 已捕获的 DOM 引用在切换后变成失效节点（测试里 fireEvent 打得是旧节点，
 *      真实场景里则是外部 ref / 焦点 / 输入法状态丢失）；
 *   2. 禁用→启用瞬间按钮闪一下、丢失焦点。
 * 现在**始终**返回同一个 span 包裹的树，只切换 Tooltip 的 title 是否为空。
 */
export default function DisabledTooltipButton({
  disabled,
  disabledReason,
  children,
  placement = 'top',
}: DisabledTooltipButtonProps) {
  const title = disabled && disabledReason ? disabledReason : ''
  return (
    <Tooltip title={title} arrow placement={placement} disableHoverListener={!title}>
      {/* span 包裹：MUI Tooltip 对 disabled 元素不触发事件，必须套一层可接收事件的容器 */}
      <span style={{ display: 'inline-flex' }}>{children}</span>
    </Tooltip>
  )
}
