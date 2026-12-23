'use client';

import { ConnectPanel } from '@/components/connect';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';

interface ConnectAgentModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function ConnectAgentModal({ open, onOpenChange }: ConnectAgentModalProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent size="lg">
        <DialogHeader>
          <DialogTitle className="sm:text-3xl">connect your tools</DialogTitle>
          <DialogDescription className="text-lg">
            One line in your terminal, or hand it to your agent.
          </DialogDescription>
        </DialogHeader>
        <ConnectPanel />
      </DialogContent>
    </Dialog>
  );
}
