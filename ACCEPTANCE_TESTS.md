# KENT MOBILE — Manual acceptance checklist

Run these checks with a dedicated test user account and a separate staff account. Do not use real customer tickets for destructive or rate-limit tests.

## Ticket creation and attachments

- [ ] Create a ticket without attachments. Confirm it receives a unique ID and appears once in STAFF.
- [ ] Create a ticket with a three-photo Telegram album. Confirm one album is collected, the counter reaches 3/3 once, and STAFF receives the photos together.
- [ ] Create a ticket with one video. Confirm it is forwarded and can be reopened from ticket history.
- [ ] Verify a video over 50 MB and a document over 10 MB are rejected with a clear message.
- [ ] Paste an HTTPS link into the description. Confirm it is clickable in the preview and STAFF card.
- [ ] Include text resembling HTML in the description. Confirm it is displayed as text, not interpreted as markup.

## Conversation and history

- [ ] Send a three-photo album as a user reply, then immediately send a text reply. Confirm both are stored and delivered in the correct order.
- [ ] Send a three-photo album as a staff reply. Confirm the user receives it as one album.
- [ ] Send a video in each direction and confirm it appears in conversation history and can be reopened.
- [ ] Have staff take an unassigned ticket. Confirm the user receives the assignment notification.
- [ ] Reassign a ticket from the owner panel. Confirm the user receives the new assignment notification.
- [ ] Change the ticket status several times. Confirm the user sees the chronological status history in My Tickets.

## Permissions and anti-spam

- [ ] Confirm a specialist can access only tickets assigned to them.
- [ ] Confirm an admin can view and manage all tickets and can use /stats.
- [ ] Confirm a specialist cannot use /stats or owner-only commands.
- [ ] Temporarily block the test user for one minute with /tempblock ID 1 reason. Confirm new ticket creation is denied.
- [ ] Open /tempblocks, remove the test restriction, and confirm the user can create tickets again.
- [ ] Send more than 10 user replies within one minute. Confirm further replies are throttled and the conversation state remains usable.
- [ ] Confirm the two-minute new-ticket cooldown, maximum three active tickets, and duplicate-ticket check.

## Closure and ratings

- [ ] Resolve or close a test ticket. Confirm the user can submit a 1–5 rating and optional comment.
- [ ] Confirm the review appears in the owner review panel and statistics.
- [ ] Confirm status changes, replies, blocks and staff-management actions appear in the audit log.

## Operational checks

- [ ] Restart/redeploy the bot and confirm existing tickets and conversation history remain in PostgreSQL.
- [ ] Confirm Render health check returns 200 and the webhook starts without application errors.
- [ ] Run a backup and restore drill once off-site backup storage is configured.
