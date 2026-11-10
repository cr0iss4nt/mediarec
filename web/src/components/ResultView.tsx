import { Alert, Box, Card, CardContent, CardMedia, Chip, Link, Stack, Typography } from "@mui/material";
import { mediumName, ui, unresolvedReason } from "../i18n";
import type { Lang, ResultItem, ResultPayload } from "../types";

function Cover({ item }: { item: ResultItem }) {
  if (!item.cover_url) {
    return <Box sx={{ width: 96, minWidth: 96, bgcolor: "action.hover" }} />;
  }
  return (
    <CardMedia
      component="img"
      image={item.cover_url}
      alt={item.title}
      loading="lazy"
      referrerPolicy="no-referrer"
      sx={{ width: 96, minWidth: 96, objectFit: "cover" }}
    />
  );
}

function ItemCard({ item }: { item: ResultItem }) {
  const meta = [item.year, item.creators.slice(0, 2).join(", ")].filter(Boolean).join(" · ");
  return (
    <Card variant="outlined" sx={{ display: "flex" }}>
      <Cover item={item} />
      <CardContent sx={{ py: 1.5 }}>
        <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>
          {item.source_url ? (
            <Link href={item.source_url} target="_blank" rel="noreferrer" underline="hover">
              {item.title}
            </Link>
          ) : (
            item.title
          )}
        </Typography>
        {meta && (
          <Typography variant="caption" color="text.secondary">
            {meta}
          </Typography>
        )}
        <Typography variant="body2" sx={{ mt: 0.5 }}>
          {item.reason}
        </Typography>
        {item.attribution && (
          <Typography variant="caption" color="text.disabled">
            {item.attribution}
          </Typography>
        )}
      </CardContent>
    </Card>
  );
}

export default function ResultView({ result, lang }: { result: ResultPayload; lang: Lang }) {
  const groups = new Map<string, ResultItem[]>();
  for (const item of result.items) {
    groups.set(item.medium, [...(groups.get(item.medium) ?? []), item]);
  }
  return (
    <Stack spacing={2}>
      {result.items.length === 0 && result.unresolved.length === 0 && (
        <Typography color="text.secondary">{ui(lang, "empty")}</Typography>
      )}
      {[...groups.entries()].map(([medium, items]) => (
        <Box key={medium}>
          <Chip label={mediumName(lang, medium)} size="small" sx={{ mb: 1 }} />
          <Stack spacing={1}>
            {items.map((item) => (
              <ItemCard key={item.id} item={item} />
            ))}
          </Stack>
        </Box>
      ))}
      {result.looked_up.length > 0 && (
        <Alert severity="info" icon={false}>
          <Typography variant="caption">
            {ui(lang, "lookedUp")}:{" "}
            {result.looked_up.map((l, i) => (
              <span key={l.source_url}>
                {i > 0 && ", "}
                <Link href={l.source_url} target="_blank" rel="noreferrer">
                  {l.title}
                </Link>{" "}
                ({l.attribution})
              </span>
            ))}
          </Typography>
        </Alert>
      )}
      {result.unresolved.length > 0 && (
        <Alert severity="warning" icon={false}>
          <Typography variant="caption">
            {ui(lang, "notFound")}:{" "}
            {result.unresolved
              .map((u) => `${u.title} (${unresolvedReason(lang, u.reason)})`)
              .join("; ")}
          </Typography>
        </Alert>
      )}
    </Stack>
  );
}
