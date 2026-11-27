import { render, screen, fireEvent } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import { useState } from 'react'
import Button from '@mui/material/Button'
import DisabledTooltipButton from './DisabledTooltipButton'

describe('DisabledTooltipButton', () => {
  it('禁用→启用切换时不得重挂载按钮（DOM 节点必须保持同一份）', () => {
    function Host() {
      const [disabled, setDisabled] = useState(true)
      return (
        <>
          <button data-testid="toggle" onClick={() => setDisabled((v) => !v)}>toggle</button>
          <DisabledTooltipButton disabled={disabled} disabledReason="先填点东西">
            <Button disabled={disabled}>提交</Button>
          </DisabledTooltipButton>
        </>
      )
    }
    render(<Host />)
    const before = screen.getByRole('button', { name: '提交' })

    fireEvent.click(screen.getByTestId('toggle'))

    const after = screen.getByRole('button', { name: '提交' })
    // 同一个 DOM 节点：旧实现此处会换树，导致节点被替换、外部引用失效
    expect(after).toBe(before)
    expect(document.body.contains(before)).toBe(true)
  })

  it('已捕获的节点在启用后仍可被点击并触发回调', () => {
    const onClick = vi.fn()
    function Host() {
      const [disabled, setDisabled] = useState(true)
      return (
        <>
          <button data-testid="toggle" onClick={() => setDisabled((v) => !v)}>toggle</button>
          <DisabledTooltipButton disabled={disabled} disabledReason="先填点东西">
            <Button disabled={disabled} onClick={onClick}>执行</Button>
          </DisabledTooltipButton>
        </>
      )
    }
    render(<Host />)
    const btn = screen.getByRole('button', { name: '执行' }) // 在禁用态先拿到引用

    fireEvent.click(screen.getByTestId('toggle')) // 变为启用
    fireEvent.click(btn) // 用旧引用点击

    expect(onClick).toHaveBeenCalledTimes(1)
  })

  it('未提供原因时不渲染 tooltip 标题', () => {
    render(
      <DisabledTooltipButton disabled disabledReason={undefined}>
        <Button disabled>无原因</Button>
      </DisabledTooltipButton>,
    )
    const btn = screen.getByRole('button', { name: '无原因' })
    fireEvent.mouseOver(btn)
    // 没有 title 就不应有 tooltip 文案出现
    expect(screen.queryByText('先填点东西')).toBeNull()
  })

  it('hover 时暴露禁用原因', async () => {
    render(
      <DisabledTooltipButton disabled disabledReason="需要先选择资产">
        <Button disabled>生成</Button>
      </DisabledTooltipButton>,
    )
    fireEvent.mouseOver(screen.getByRole('button', { name: '生成' }).parentElement as Element)
    expect(await screen.findByText('需要先选择资产')).toBeInTheDocument()
  })
})
