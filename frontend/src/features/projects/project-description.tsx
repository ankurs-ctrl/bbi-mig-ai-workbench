"use client";
import type { SxProps, Theme } from '@mui/material/styles';
import { AiaText } from '@/components/ui/aia-text';

type ProjectDescriptionProps = {
  text: string;
  sx?: SxProps<Theme>;
};

/** A project's description, or a faded italic "No description" placeholder when it has none. */
export default function ProjectDescription({ text, sx }: ProjectDescriptionProps) {
  if (text) {
    return (
      <AiaText title={text} sx={sx}>
        {text}
      </AiaText>
    );
  }
  return (
    <AiaText data-testid="project-no-description" sx={[...(Array.isArray(sx) ? sx : [sx]), { fontStyle: 'italic', opacity: 0.6 }]}>
      No description
    </AiaText>
  );
}
