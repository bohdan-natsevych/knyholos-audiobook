// The items of the open screen that a person has to decide, for the "To check" of the footer.

class Checks {
  items = $state.raw<string[]>([])
  at = $state.raw<string | null>(null) // the item that was jumped to, until it is decided
  private follower: string | null = null // the one behind an item that was decided
  private show: (id: string) => void = () => {}

  set(items: string[], show: (id: string) => void): void {
    const current = this.at ?? this.follower
    if (current && !items.includes(current)) {
      const behind = this.items.slice(this.items.indexOf(current) + 1)
      this.follower = behind.find(id => items.includes(id)) ?? items[0] ?? null
      this.at = null
    }
    this.items = items
    this.show = show
  }

  next(): void {
    if (this.at) this.jump(this.items.indexOf(this.at) + 1)
    else this.jump(this.follower ? this.items.indexOf(this.follower) : 0)
  }

  previous(): void {
    const from = this.at ?? this.follower
    this.jump(from ? this.items.indexOf(from) - 1 : -1)
  }

  clear(): void {
    this.items = []
    this.at = this.follower = null
  }

  private jump(index: number): void {
    const id = this.items.at(index % this.items.length)
    if (id === undefined) return
    this.at = id
    this.follower = null
    this.show(id)
  }
}

export let checks = new Checks()

export function reset(): void {
  checks = new Checks()
}
