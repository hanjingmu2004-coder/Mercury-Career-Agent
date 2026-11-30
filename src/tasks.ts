import { z } from 'zod';

export const taskStatus = z.enum(['pending', 'in_progress', 'completed', 'deleted']);
type Task = { id: string; subject: string; description: string; status: Exclude<z.infer<typeof taskStatus>, 'deleted'> };

export class Tasks {
  private readonly tasks = new Map<string, Task>();
  private sequence = 0;

  create(subject: string, description: string) {
    if (this.tasks.size >= 50) throw new Error('Checklist full.');
    const task: Task = { id: String(++this.sequence), subject, description, status: 'pending' };
    this.tasks.set(task.id, task);
    return { ...task };
  }

  get(id: string) {
    const task = this.tasks.get(id);
    if (!task) throw new Error('Unknown task.');
    return { ...task };
  }

  list() { return [...this.tasks.values()].map(task => ({ ...task })); }

  update(id: string, status: z.infer<typeof taskStatus>) {
    const task = this.get(id);
    if (status === 'deleted') {
      this.tasks.delete(id);
      return { ...task, status };
    }
    const updated = { ...task, status };
    this.tasks.set(id, updated);
    return { ...updated };
  }
}
