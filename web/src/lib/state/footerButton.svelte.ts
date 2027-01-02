// The button that the open screen puts into the footer.
export interface FooterButton {
  text: string
  note: string
  disabled: boolean
  press(): void
}

class FooterButtons {
  current = $state.raw<FooterButton | null>(null)
}

export let footerButton = new FooterButtons()

export function reset(): void {
  footerButton = new FooterButtons()
}
