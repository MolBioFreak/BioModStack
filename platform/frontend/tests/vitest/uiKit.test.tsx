import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
    Badge,
    Button,
    Card,
    CardContent,
    CardHeader,
    CardTitle,
    EmptyState,
    SectionHeader,
    Tabs,
    TabsContent,
    TabsList,
    TabsTrigger,
} from '../../src/components/ui';
import { ExecutionPlanApproval, type ExecutionPlanPreview } from '../../src/components/ExecutionPlanApproval';

let host: HTMLDivElement | null = null;
let root: Root | null = null;

afterEach(async () => {
    if (root) {
        await act(async () => {
            root?.unmount();
        });
        root = null;
    }
    host?.remove();
    host = null;
});

async function mount(node: React.ReactElement) {
    host = document.createElement('div');
    document.body.appendChild(host);
    root = createRoot(host);
    await act(async () => {
        root?.render(node);
    });
}

describe('BMS UI Component Kit', () => {
    it('renders Button, Badge, Card, Tabs, SectionHeader, and EmptyState cleanly', async () => {
        const onClick = vi.fn();
        await mount(
            <Card>
                <CardHeader>
                    <CardTitle>Kit Smoke</CardTitle>
                    <Badge variant='success'>Ready</Badge>
                </CardHeader>
                <CardContent>
                    <SectionHeader
                        title='Controls'
                        actions={<Button variant='primary' onClick={onClick}>Run</Button>}
                    />
                    <Tabs defaultValue='a'>
                        <TabsList>
                            <TabsTrigger value='a'>First</TabsTrigger>
                            <TabsTrigger value='b'>Second</TabsTrigger>
                        </TabsList>
                        <TabsContent value='a'>Panel A</TabsContent>
                        <TabsContent value='b'>Panel B</TabsContent>
                    </Tabs>
                    <EmptyState title='Nothing here' description='Add an item to begin.' />
                </CardContent>
            </Card>,
        );

        expect(host?.textContent).toContain('Kit Smoke');
        expect(host?.textContent).toContain('Panel A');
        expect(host?.textContent).toContain('Nothing here');

        const runBtn = Array.from(host?.querySelectorAll('button') ?? []).find((b) => b.textContent === 'Run');
        expect(runBtn).toBeTruthy();
        await act(async () => {
            runBtn?.click();
        });
        expect(onClick).toHaveBeenCalledTimes(1);
    });

    it('renders ExecutionPlanApproval dialog on Radix UI primitives and enforces admissibility', async () => {
        const finish = vi.fn();
        const preview: ExecutionPlanPreview = {
            schema: 'bms.job.execution-preview.v1',
            approval_digest: 'sha256:abc123',
            admissible: true,
            request: { model_id: 'boltz2', mode: 'fold', execution_target_id: 'local' },
            plan: {
                requested_json: { recycles: 3 },
                effective_json: { recycles: 3, diffusion_samples: 1 },
                source_identity: { revision: 'deadbeef', tree: 'cafebabe' },
                metadata: {
                    static_components: [{ component_key: 'boltz2-core' }],
                    dynamic_templates: [],
                    external_services: [],
                },
            },
            deferred_preparation: [],
            blockers: [],
        };

        await mount(<ExecutionPlanApproval preview={preview} finish={finish} />);
        const dialog = document.body.querySelector('[role=dialog]');
        expect(dialog).toBeTruthy();
        expect(dialog?.textContent).toContain('Review remote execution plan');
        expect(dialog?.textContent).toContain('diffusion_samples');

        const toggleBtn = Array.from(document.body.querySelectorAll('button')).find((b) =>
            b.textContent?.includes('Show all settings'),
        );
        expect(toggleBtn).toBeTruthy();
        await act(async () => {
            toggleBtn?.click();
        });
        expect(dialog?.textContent).toContain('recycles');

        const approveBtn = Array.from(document.body.querySelectorAll('button')).find((b) =>
            b.textContent?.includes('Approve and submit'),
        );
        expect(approveBtn?.hasAttribute('disabled')).toBe(false);
        await act(async () => {
            approveBtn?.click();
        });
        expect(finish).toHaveBeenCalledWith(true);
    });
});
