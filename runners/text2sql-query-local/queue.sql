CREATE TABLE `live_jobs` (
	`id` text PRIMARY KEY NOT NULL,
	`user_id` text NOT NULL,
	`request_key` text NOT NULL,
	`payload` text NOT NULL,
	`status` text NOT NULL,
	`result` text,
	`created_at` integer NOT NULL,
	`started_at` integer,
	`finished_at` integer,
	`lease_until` integer,
	`claim_token` text
);
--> statement-breakpoint
CREATE UNIQUE INDEX `live_jobs_request` ON `live_jobs` (`user_id`,`request_key`);--> statement-breakpoint
CREATE INDEX `live_jobs_queue` ON `live_jobs` (`status`,`created_at`);--> statement-breakpoint
CREATE TABLE `live_workers` (
	`id` text PRIMARY KEY NOT NULL,
	`seen_at` integer NOT NULL,
	`info` text NOT NULL
);
