import { Box, Text, useStdout } from 'ink';

export const colors = {
  bright: '#ffcc96',
  copper: '#d88c56',
  border: '#895f49',
  text: '#eee0d4',
  muted: '#a79aab',
  user: '#82cbc9',
  success: '#9bceac',
  warning: '#efb96b',
};

const relief = ['#392839', '#614650', '#8d5d57', '#b87a5b', '#dfaa7c', '#ffe2b8'];
const shades = '·░▒▓▦█';
const craters = [
  [-0.43, -0.3, 0.22], [0.23, -0.48, 0.14], [-0.11, 0.31, 0.26],
  [-0.64, 0.3, 0.14], [0.48, 0.26, 0.17], [-0.24, -0.72, 0.09],
];

export function MercuryBanner({ mode = 'plan' }: { mode?: 'plan' | 'act' }) {
  const { stdout } = useStdout();
  const columns = stdout.columns || 80;
  const rows = stdout.rows || 24;
  const height = Math.max(4, Math.min(24, Math.floor((columns - 4) / 2.2), rows - 10));
  const width = Math.floor(height * 2.2);
  return (
    <Box width={columns} flexDirection="column" alignItems="center" paddingTop={1}>
      {Array.from({ length: height }, (_, row) => (
        <Text key={row}>
          {Array.from({ length: width }, (_, column) => {
            const x = (2 * column + 1) / width - 1;
            const y = (2 * row + 1) / height - 1;
            const radius = x * x + y * y;
            if (radius >= 1) return ' ';
            const light = 0.72 * Math.sqrt(1 - radius) - 0.56 * x - 0.34 * y;
            let terrain = 0.11 * Math.sin(column * 6.21 + row * 4.7) * Math.cos(row * 2.31);
            for (const [cx, cy, size] of craters) {
              const distance = Math.hypot(x - cx, y - cy) / size;
              if (distance < 0.8) terrain -= 0.28;
              else if (distance < 1.05) terrain += 0.19;
            }
            const shade = Math.max(0, Math.min(5, Math.floor((light + terrain) * 6)));
            return <Text key={column} color={relief[shade]}>{shades[shade]}</Text>;
          })}
        </Text>
      ))}
      <Box marginTop={1} flexDirection="column" alignItems="center">
        <Text bold color={colors.bright}>M E R C U R Y</Text>
        <Text color={mode === 'act' ? colors.copper : colors.muted}>
          {mode === 'act' ? 'Coding mode' : 'Read-only plan'}
        </Text>
      </Box>
    </Box>
  );
}
