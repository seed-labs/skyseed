#!/usr/bin/perl
# 服务器侧的裸 TCP 回显：收到 "PING <seq>" 回 "PONG <seq>"。
# 不做 telnet 协商，只为应用层往返提供最小判据。
#
# 用法: echo_server.pl [port]
use strict;
use warnings;
use IO::Socket::INET;

my $port = shift // 9000;

my $server = IO::Socket::INET->new(
    LocalPort => $port, Proto => 'tcp', Listen => 16, Reuse => 1,
) or die "listen on $port failed: $!\n";

$SIG{CHLD} = 'IGNORE';
while (my $client = $server->accept) {
    my $pid = fork();
    next unless defined $pid;
    if ($pid == 0) {
        close $server;
        $client->autoflush(1);
        while (my $line = <$client>) {
            if ($line =~ /PING\s+(\d+)/) {
                print $client "PONG $1\n";
            }
        }
        close $client;
        exit 0;
    }
    close $client;
}
