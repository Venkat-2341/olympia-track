-- Global reference data (primary / olympia_track).
USE olympia_track;

INSERT INTO Sport VALUES
(1, 'Athletics',  'Individual', NULL),
(2, 'Football',   'Team',       11),
(3, 'Badminton',  'Dual',       2),
(4, 'Cricket',    'Team',       11),
(5, 'Basketball', 'Team',       5),
(6, 'Tennis',     'Dual',       2),
(7, 'Volleyball', 'Team',       6),
(8, 'Swimming',   'Individual', NULL);

INSERT INTO Venue VALUES
(1, 'Main Athletic Track',   'Central Sports Complex, IITGN', 2000, 'Synthetic'),
(2, 'Football Ground',       'North Campus, IITGN',           3000, 'Natural Grass'),
(3, 'Indoor Badminton Hall', 'Sports Block A, IITGN',         500,  'Wooden'),
(4, 'Cricket Stadium',       'East Campus, IITGN',            5000, 'Natural Grass'),
(5, 'Basketball Court',      'Sports Block B, IITGN',         800,  'Concrete'),
(6, 'Tennis Courts',         'South Campus, IITGN',           400,  'Clay'),
(7, 'Volleyball Arena',      'Sports Block A, IITGN',         600,  'Wooden'),
(8, 'Swimming Pool Complex', 'Aquatic Center, IITGN',         300,  'Tile');

INSERT INTO Tournament VALUES
(1, 'Winter Sports Championship', '2025-02-01', '2025-02-28', 'Internal college championship', 'Completed'),
(2, 'Inter-IIT Sports Meet',      '2025-03-01', '2025-03-20', 'Annual inter-college meet', 'Ongoing'),
(3, 'Summer Aquatics League',     '2025-04-01', '2025-04-15', 'Swimming and water sports', 'Upcoming');

INSERT INTO Team VALUES
(1,  'Thunder Sprinters (Aarav)', 13, 1, 1, '2024-08-15'),
(2,  'Thunder Sprinters (Arjun)', 13, 5, 1, '2024-08-15'),
(3,  'Thunder Sprinters (Sid)',   13, 9, 1, '2024-08-15'),
(4,  'Shuttle Stars (Meera)',     14, 2, 3, '2024-08-20'),
(5,  'Shuttle Stars (Kavya)',     14, 6, 3, '2024-08-20'),
(6,  'Tennis Aces (Priya)',       16, 4, 6, '2024-09-05'),
(7,  'Tennis Aces (Ananya)',      16, 8, 6, '2024-09-05'),
(8,  'Aqua Sharks (Diya)',        14, 12, 8, '2024-09-15'),
(9,  'IITGN FC Alpha',            15, 7, 2, '2024-08-10'),
(10, 'IITGN FC Beta',             15, 3, 2, '2024-10-01'),
(11, 'Cricket XI Lions',          17, 11, 4, '2024-08-12'),
(12, 'Hoop Warriors',             16, 1, 5, '2024-09-01'),
(13, 'Volley Vipers',             13, 2, 7, '2024-09-10'),
(14, 'Shuttle Queens (Doubles)',  14, 2, 3, '2024-09-01'),
(15, 'Tennis Duo (Doubles)',      16, 4, 6, '2024-09-01');

INSERT INTO Event VALUES
(1,  '100m Sprint Finals',            1, '2025-02-15', '09:00:00', '10:30:00', 1, 1, 'Completed', 'Final'),
(2,  '200m Sprint Heats',             1, '2025-02-15', '11:00:00', '12:30:00', 1, 1, 'Completed', 'Heats'),
(3,  'Inter-College Football Match',  1, '2025-02-20', '14:00:00', '16:00:00', 2, 2, 'Completed', 'Group Stage'),
(4,  'Badminton Singles Open',        2, '2025-03-05', '10:00:00', '13:00:00', 3, 3, 'Completed', 'Final'),
(5,  'Badminton Doubles Championship',2, '2025-03-06', '10:00:00', '14:00:00', 3, 3, 'Completed', 'Final'),
(6,  'Cricket T20 League Match 1',    2, '2025-03-10', '09:00:00', '13:00:00', 4, 4, 'Completed', 'Group Stage'),
(7,  'Cricket T20 League Match 2',    2, '2025-03-12', '09:00:00', '13:00:00', 4, 4, 'Completed', 'Group Stage'),
(8,  'Basketball 3v3 Tournament',     2, '2025-03-15', '15:00:00', '18:00:00', 5, 5, 'Completed', 'Final'),
(9,  'Tennis Singles Open',           2, '2025-03-20', '08:00:00', '12:00:00', 6, 6, 'Ongoing',   'Semi-Final'),
(10, 'Volleyball Inter-Hostel',       2, '2025-03-25', '16:00:00', '19:00:00', 7, 7, 'Scheduled', 'Final'),
(11, '400m Relay Championship',       3, '2025-04-01', '10:00:00', '12:00:00', 1, 1, 'Scheduled', 'Final'),
(12, 'Football League Finals',        3, '2025-04-05', '14:00:00', '16:30:00', 2, 2, 'Scheduled', 'Final'),
(13, 'Swimming 50m Freestyle',        3, '2025-04-10', '09:00:00', '11:00:00', 8, 8, 'Scheduled', 'Final'),
(14, 'Annual Sports Day - Athletics', 3, '2025-04-20', '08:00:00', '17:00:00', 1, 1, 'Scheduled', 'All Day'),
(15, 'Cricket T20 Finals',            3, '2025-04-25', '09:00:00', '14:00:00', 4, 4, 'Scheduled', 'Final');

INSERT INTO Participation VALUES
(1,  1,  1,  '10.85s',  1, 'Win', 'Gold medal - personal best'),
(2,  2,  1,  '11.02s',  2, 'Loss', 'Silver medal'),
(3,  3,  1,  '11.30s',  3, 'Loss', 'Bronze medal'),
(4,  1,  2,  '21.50s',  2, 'Loss', 'Close finish'),
(5,  2,  2,  '21.20s',  1, 'Win', 'New campus record'),
(6,  9,  3,  '2 goals', 1, 'Win', 'Man of the match'),
(7,  4,  4,  '21-15, 21-18', 1, 'Win', 'Won singles title'),
(8,  5,  4,  '18-21, 21-19', 2, 'Loss', 'Runner-up'),
(9,  14, 5,  '21-12, 21-16', 1, 'Win', 'Dominant doubles win'),
(10, 11, 6,  '145 runs', 1, 'Win', 'High scoring game'),
(11, 11, 7,  '120 runs', 2, 'Loss', 'Close defeat'),
(12, 12, 8,  '18 pts',  1, 'Win', 'Tournament MVP'),
(13, 6,  9,  '45 runs', NULL, 'Qualified', 'Reached finals'),
(14, 7,  9,  '28 runs', NULL, 'Eliminated', 'Good effort'),
(15, 13, 10, '3-1 Sets', NULL, 'Qualified', 'Semi-finals next'),
(16, 9,  12, 'Pending', NULL, 'Qualified', 'Finals spot secured'),
(17, 8,  13, '30.5s',   1, 'Win', 'School record'),
(18, 1,  14, 'Participating', NULL, 'Qualified', NULL),
(19, 2,  14, 'Participating', NULL, 'Qualified', NULL),
(20, 11, 15, 'Pending', NULL, 'Qualified', 'Finals');

INSERT INTO Equipment VALUES
(1,  'Football',           20, 'Good', 2),
(2,  'Badminton Racket',   15, 'Good', 3),
(3,  'Shuttlecock (Box)',  30, 'New',  3),
(4,  'Cricket Bat',        10, 'Good', 4),
(5,  'Cricket Ball (Box)', 25, 'New',  4),
(6,  'Basketball',         12, 'Good', 5),
(7,  'Tennis Racket',       8, 'Fair', 6),
(8,  'Tennis Ball (Can)',  20, 'New',  6),
(9,  'Volleyball',         10, 'Good', 7),
(10, 'Swimming Goggles',   15, 'New',  8),
(11, 'Starting Blocks',     6, 'Good', 1),
(12, 'Stopwatch',          10, 'Good', NULL),
(13, 'First Aid Kit',       5, 'Good', NULL),
(14, 'Cone Markers (Set)', 20, 'New',  NULL),
(15, 'Resistance Bands',   12, 'New',  NULL);

INSERT INTO PracticeSession VALUES
(1,  1,  1, '2025-02-10', '06:00:00', '08:00:00'),
(2,  2,  1, '2025-02-12', '06:00:00', '08:00:00'),
(3,  9,  2, '2025-02-11', '16:00:00', '18:00:00'),
(4,  9,  2, '2025-02-13', '16:00:00', '18:00:00'),
(5,  4,  3, '2025-02-25', '17:00:00', '19:00:00'),
(6,  14, 3, '2025-03-01', '17:00:00', '19:00:00'),
(7,  11, 4, '2025-03-05', '07:00:00', '10:00:00'),
(8,  11, 4, '2025-03-08', '07:00:00', '10:00:00'),
(9,  12, 5, '2025-03-10', '15:00:00', '17:00:00'),
(10, 12, 5, '2025-03-12', '15:00:00', '17:00:00'),
(11, 6,  6, '2025-03-15', '06:30:00', '08:30:00'),
(12, 13, 7, '2025-03-18', '16:00:00', '18:00:00'),
(13, 8,  8, '2025-03-20', '07:00:00', '09:00:00'),
(14, 1,  1, '2025-03-25', '06:00:00', '08:00:00'),
(15, 9,  2, '2025-03-28', '16:00:00', '18:00:00'),
(16, 9,  2, '2025-03-30', '14:00:00', '16:00:00'),
(17, 11, 4, '2025-04-01', '07:00:00', '10:00:00'),
(18, 11, 4, '2025-04-03', '07:00:00', '10:00:00');

